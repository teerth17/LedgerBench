"""The inference port and safe errors exposed to its caller."""

from enum import StrEnum
from typing import Protocol

from ledgerbench.model_adapters.contracts import (
    AssistantMessage,
    ModelCapabilities,
    ModelIdentity,
    ModelRequest,
    ModelResponse,
    ToolMessage,
)


class ModelErrorCode(StrEnum):
    AUTHENTICATION = "authentication"
    RATE_LIMIT = "rate_limit"
    TIMEOUT = "timeout"
    CONNECTION = "connection"
    INVALID_REQUEST = "invalid_request"
    UNSUPPORTED_CAPABILITY = "unsupported_capability"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    MALFORMED_RESPONSE = "malformed_response"
    UNKNOWN = "unknown"


_ERROR_MESSAGES = {
    ModelErrorCode.AUTHENTICATION: "Model authentication failed.",
    ModelErrorCode.RATE_LIMIT: "The model rate limit was reached.",
    ModelErrorCode.TIMEOUT: "Model generation timed out.",
    ModelErrorCode.CONNECTION: "The model connection failed.",
    ModelErrorCode.INVALID_REQUEST: "The model request is invalid.",
    ModelErrorCode.UNSUPPORTED_CAPABILITY: "The adapter does not support the requested capability or setting.",
    ModelErrorCode.PROVIDER_UNAVAILABLE: "The model provider is unavailable.",
    ModelErrorCode.MALFORMED_RESPONSE: "The model returned an invalid response.",
    ModelErrorCode.UNKNOWN: "Model generation failed.",
}
_TRANSIENT = {
    ModelErrorCode.RATE_LIMIT,
    ModelErrorCode.TIMEOUT,
    ModelErrorCode.CONNECTION,
    ModelErrorCode.PROVIDER_UNAVAILABLE,
}


class ModelAdapterError(Exception):
    """A normalized failure without provider messages, headers, or credentials."""

    def __init__(self, code: ModelErrorCode, *, retryable: bool | None = None) -> None:
        self.code = code
        self.retryable = code in _TRANSIENT if retryable is None else retryable
        super().__init__(_ERROR_MESSAGES[code])


class ModelAdapter(Protocol):
    @property
    def identity(self) -> ModelIdentity: ...

    @property
    def capabilities(self) -> ModelCapabilities: ...

    async def generate(self, request: ModelRequest) -> ModelResponse: ...


def require_supported_request(request: ModelRequest, capabilities: ModelCapabilities) -> None:
    """Reject unsupported inputs before sending or consuming a generation request."""
    config = request.config
    calls = [
        message.tool_calls for message in request.messages if isinstance(message, AssistantMessage)
    ]
    has_results = any(isinstance(message, ToolMessage) for message in request.messages)
    required = (
        (bool(request.tools or any(calls) or has_results), capabilities.tool_calls),
        (
            config.allow_multiple_tool_calls is not None or any(len(batch) > 1 for batch in calls),
            capabilities.multiple_tool_calls,
        ),
        (config.temperature is not None, capabilities.temperature),
        (config.max_output_tokens is not None, capabilities.max_output_tokens),
        (config.seed is not None, capabilities.seed),
    )
    if any(requested and not supported for requested, supported in required):
        raise ModelAdapterError(ModelErrorCode.UNSUPPORTED_CAPABILITY)


def require_compatible_response(
    request: ModelRequest, response: ModelResponse, capabilities: ModelCapabilities
) -> None:
    """Check call availability and correlation without inspecting tool arguments."""
    calls = response.tool_calls
    if not calls:
        return
    if not capabilities.tool_calls or (
        len(calls) > 1
        and (
            not capabilities.multiple_tool_calls
            or request.config.allow_multiple_tool_calls is False
        )
    ):
        raise ModelAdapterError(ModelErrorCode.MALFORMED_RESPONSE)
    prior_ids = {
        call.call_id
        for message in request.messages
        if isinstance(message, AssistantMessage)
        for call in message.tool_calls
    }
    if any(call.call_id in prior_ids for call in calls):
        raise ModelAdapterError(ModelErrorCode.MALFORMED_RESPONSE)
