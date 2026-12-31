"""OpenRouter inference via the official OpenAI-compatible async client."""

import asyncio
import json
from collections import OrderedDict
from typing import TYPE_CHECKING, Any, Self

from openai import (
    APIConnectionError,
    APIError,
    APIResponseValidationError,
    APIStatusError,
    APITimeoutError,
    AsyncOpenAI,
    DefaultAsyncHttpxClient,
)
from pydantic import ValidationError

from ledgerbench.model_adapters.adapter import (
    ModelAdapterError,
    ModelErrorCode,
    require_compatible_response,
    require_supported_request,
)
from ledgerbench.model_adapters.contracts import (
    AssistantMessage,
    ModelCapabilities,
    ModelIdentity,
    ModelMessage,
    ModelRequest,
    ModelResponse,
)
from ledgerbench.model_adapters.openrouter_settings import OpenRouterSettings
from ledgerbench.model_adapters.openrouter_wire import (
    normalize_response,
    response_error,
    translate_message,
)

if TYPE_CHECKING:
    from httpx import AsyncBaseTransport

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
_HISTORY_LIMIT = 512
_CAPABILITIES = ModelCapabilities(
    tool_calls=True, multiple_tool_calls=True, temperature=True, max_output_tokens=True, seed=True
)


class _OpenRouterClient(AsyncOpenAI):
    @property
    def default_headers(self) -> dict[str, str]:
        # Do not forward ambient native OpenAI headers, including OPENAI_CUSTOM_HEADERS.
        return {
            "Accept": "application/json",
            "Content-Type": "application/json",
            **self.auth_headers,
        }


class OpenRouterModelAdapter:
    """Own the SDK client and any injected transport; close with async with or aclose."""

    def __init__(
        self,
        settings: OpenRouterSettings | None = None,
        *,
        transport: "AsyncBaseTransport | None" = None,
        capabilities: ModelCapabilities = _CAPABILITIES,
    ) -> None:
        if settings is None:
            settings = self._load_settings()
        self._identity = ModelIdentity(
            adapter="openrouter", adapter_version="1.0", model=settings.model
        )
        self._capabilities = ModelCapabilities.model_validate(capabilities)
        self._default_max_tokens = settings.max_output_tokens
        self._timeout_seconds = settings.timeout_seconds
        self._history: OrderedDict[str, tuple[str, str]] = OrderedDict()
        self._client = _OpenRouterClient(
            api_key=settings.api_key.get_secret_value(),
            admin_api_key="",
            organization="",
            project="",
            webhook_secret="",
            base_url=OPENROUTER_BASE_URL,
            timeout=self._timeout_seconds,
            max_retries=0,
            http_client=DefaultAsyncHttpxClient(
                transport=transport, follow_redirects=False, trust_env=False
            ),
        )

    @classmethod
    def for_model(cls, model: str) -> Self:
        """Bind the existing provider to the explicitly requested model."""
        return cls(cls._load_settings(model))

    @staticmethod
    def _load_settings(model: str | None = None) -> OpenRouterSettings:
        try:
            return OpenRouterSettings(**({"model": model} if model is not None else {}))
        except ValidationError as error:
            has_key_error = any(
                item["loc"] == ("api_key",) for item in error.errors(include_input=False)
            )
        raise ModelAdapterError(
            ModelErrorCode.AUTHENTICATION if has_key_error else ModelErrorCode.INVALID_REQUEST
        ) from None

    @property
    def identity(self) -> ModelIdentity:
        return self._identity

    @property
    def capabilities(self) -> ModelCapabilities:
        return self._capabilities

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        self._history.clear()
        await self._client.close()

    def _message(self, message: ModelMessage) -> dict[str, Any]:
        if not isinstance(message, AssistantMessage) or message.response_id is None:
            return translate_message(message)
        stored = self._history.get(message.response_id)
        if stored is None or stored[0] != message.model_dump_json():
            raise ModelAdapterError(ModelErrorCode.INVALID_REQUEST)
        return json.loads(stored[1])

    def _payload(self, request: ModelRequest) -> dict[str, Any]:
        config = request.config
        provider: dict[str, Any] = {"require_parameters": True, "allow_fallbacks": False}
        if self.identity.model.endswith(":free"):
            provider["max_price"] = {"prompt": 0, "completion": 0, "request": 0}
        payload = {
            "model": self.identity.model,
            "messages": [self._message(message) for message in request.messages],
            "stream": False,
            "max_completion_tokens": config.max_output_tokens or self._default_max_tokens,
            "extra_body": {"provider": provider},
        }
        if request.tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": tool.name,
                        "description": tool.description,
                        "parameters": tool.input_schema,
                    },
                }
                for tool in request.tools
            ]
        for key, value in (
            ("temperature", config.temperature),
            ("seed", config.seed),
            ("parallel_tool_calls", config.allow_multiple_tool_calls),
        ):
            if value is not None:
                payload[key] = value
        return payload

    async def _send(self, payload: dict[str, Any], timeout: float) -> bytes:
        try:
            async with asyncio.timeout(timeout):
                response = await self._client.chat.completions.with_raw_response.create(
                    **payload, timeout=timeout
                )
                return response.http_response.content
        except (APITimeoutError, TimeoutError):
            failure = ModelAdapterError(ModelErrorCode.TIMEOUT)
        except APIConnectionError:
            failure = ModelAdapterError(ModelErrorCode.CONNECTION)
        except APIStatusError as error:
            failure = response_error(error.body, error.status_code)
        except APIResponseValidationError:
            failure = ModelAdapterError(ModelErrorCode.MALFORMED_RESPONSE)
        except APIError:
            failure = ModelAdapterError(ModelErrorCode.UNKNOWN)
        raise failure

    async def generate(self, request: ModelRequest) -> ModelResponse:
        if self._client.is_closed():
            raise ModelAdapterError(ModelErrorCode.INVALID_REQUEST)
        try:
            snapshot = ModelRequest.model_validate(request)
        except ValidationError:
            snapshot = None
        if snapshot is None:
            raise ModelAdapterError(ModelErrorCode.INVALID_REQUEST)
        require_supported_request(snapshot, self.capabilities)
        timeout = min(snapshot.config.timeout_seconds, self._timeout_seconds)
        body = await self._send(self._payload(snapshot), timeout)
        try:
            response, continuation = normalize_response(body, self.identity.model)
        except (ValueError, KeyError, RecursionError):
            response = None
        if response is None:
            raise ModelAdapterError(ModelErrorCode.MALFORMED_RESPONSE)
        require_compatible_response(snapshot, response, self.capabilities)
        if continuation is not None:
            if response.response_id in self._history:
                raise ModelAdapterError(ModelErrorCode.MALFORMED_RESPONSE)
            self._history[response.response_id] = (
                response.to_assistant_message().model_dump_json(),
                continuation,
            )
            if len(self._history) > _HISTORY_LIMIT:
                self._history.popitem(last=False)
        return response
