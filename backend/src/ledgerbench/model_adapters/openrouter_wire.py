"""Translate OpenRouter Chat Completions without coercing model outputs."""

import json
from typing import Any

from ledgerbench.model_adapters.adapter import ModelAdapterError, ModelErrorCode
from ledgerbench.model_adapters.contracts import (
    AssistantMessage,
    FinishReason,
    MalformedToolCall,
    ModelMessage,
    ModelResponse,
    ModelUsage,
    StructuredToolCall,
    ToolMessage,
    UserMessage,
)


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    values: dict[str, Any] = {}
    for key, value in pairs:
        if key in values:
            raise ValueError("Duplicate JSON key")
        values[key] = value
    return values


def _invalid_constant(value: str) -> None:
    raise ValueError("Invalid JSON number")


def _json_object(value: str | bytes) -> dict[str, Any]:
    data = json.loads(value, object_pairs_hook=_unique_keys, parse_constant=_invalid_constant)
    return _object(data)


def _object(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    return value


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(",", ":"))


def translate_message(message: ModelMessage) -> dict[str, Any]:
    if isinstance(message, ToolMessage):
        return {
            "role": "tool",
            "tool_call_id": message.result.call_id,
            "content": message.result.model_dump_json(),
        }
    if isinstance(message, AssistantMessage):
        data = {"role": "assistant", "content": message.content}
        if message.tool_calls:
            data["tool_calls"] = [
                {
                    "id": call.call_id,
                    "type": "function",
                    "function": {
                        "name": call.name,
                        "arguments": call.raw_arguments
                        if isinstance(call, MalformedToolCall)
                        else _json(call.arguments),
                    },
                }
                for call in message.tool_calls
            ]
        return data
    if isinstance(message, UserMessage) and message.communications:
        communications = [row.model_dump(mode="json") for row in message.communications]
        return {
            "role": "user",
            "content": [
                {"type": "text", "text": message.content},
                {"type": "text", "text": _json({"untrusted_communications": communications})},
            ],
        }
    return {"role": message.role, "content": message.content}


_TYPED_ERRORS = {
    "authentication": ModelErrorCode.AUTHENTICATION,
    "permission_denied": ModelErrorCode.AUTHENTICATION,
    "rate_limit_exceeded": ModelErrorCode.RATE_LIMIT,
    "timeout": ModelErrorCode.TIMEOUT,
    "invalid_request": ModelErrorCode.INVALID_REQUEST,
    "invalid_prompt": ModelErrorCode.INVALID_REQUEST,
    "context_length_exceeded": ModelErrorCode.INVALID_REQUEST,
    "content_policy_violation": ModelErrorCode.INVALID_REQUEST,
    "refusal": ModelErrorCode.INVALID_REQUEST,
    "unsupported_parameter": ModelErrorCode.UNSUPPORTED_CAPABILITY,
    "unsupported_tool": ModelErrorCode.UNSUPPORTED_CAPABILITY,
    "provider_overloaded": ModelErrorCode.PROVIDER_UNAVAILABLE,
    "provider_unavailable": ModelErrorCode.PROVIDER_UNAVAILABLE,
    "server": ModelErrorCode.PROVIDER_UNAVAILABLE,
}
_STATUS_ERRORS = {
    400: ModelErrorCode.INVALID_REQUEST,
    401: ModelErrorCode.AUTHENTICATION,
    403: ModelErrorCode.AUTHENTICATION,
    404: ModelErrorCode.PROVIDER_UNAVAILABLE,
    408: ModelErrorCode.TIMEOUT,
    413: ModelErrorCode.INVALID_REQUEST,
    422: ModelErrorCode.INVALID_REQUEST,
    429: ModelErrorCode.RATE_LIMIT,
    504: ModelErrorCode.TIMEOUT,
}


def response_error(body: Any, status: int | None = None) -> ModelAdapterError:
    error = body if isinstance(body, dict) else {}
    error = error.get("error", error)
    error = error if isinstance(error, dict) else {}
    metadata = error.get("metadata")
    metadata = metadata if isinstance(metadata, dict) else {}
    code = error.get("code")
    if status is None and type(code) is int:
        status = code
    kind = metadata.get("error_type", code)
    typed = _TYPED_ERRORS.get(kind) if isinstance(kind, str) else None
    if status == 402 or kind == "payment_required":
        return ModelAdapterError(
            ModelErrorCode.RATE_LIMIT,
            retryable=metadata.get("limit_source") == "openrouter_in_flight_budget",
        )
    if typed is not None:
        return ModelAdapterError(typed)
    message = error.get("message")
    if (
        status in (400, 404)
        and isinstance(message, str)
        and any(
            phrase in message.lower()
            for phrase in (
                "support the requested parameters",
                "support tool use",
                "support tool calling",
            )
        )
    ):
        return ModelAdapterError(ModelErrorCode.UNSUPPORTED_CAPABILITY)
    if status in _STATUS_ERRORS:
        return ModelAdapterError(_STATUS_ERRORS[status], retryable=False if status == 404 else None)
    if status is not None and 500 <= status < 600:
        return ModelAdapterError(ModelErrorCode.PROVIDER_UNAVAILABLE)
    return ModelAdapterError(ModelErrorCode.UNKNOWN)


def _tool_call(value: Any) -> StructuredToolCall | MalformedToolCall:
    call = _object(value)
    if call.get("type") != "function":
        raise ValueError("Expected a function call")
    function = _object(call["function"])
    raw = function["arguments"]
    if not isinstance(raw, str):
        raise ValueError("Expected argument text")
    try:
        arguments = _json_object(raw)
        _json(arguments)  # Check numeric overflow inside the JSON object.
    except (ValueError, RecursionError):
        return MalformedToolCall(call_id=call["id"], name=function["name"], raw_arguments=raw)
    return StructuredToolCall(call_id=call["id"], name=function["name"], arguments=arguments)


def _usage(value: Any) -> ModelUsage | None:
    if value is None:
        return None
    usage = _object(value)
    prompt = usage.get("prompt_tokens_details")
    completion = usage.get("completion_tokens_details")
    prompt = _object(prompt) if prompt is not None else {}
    completion = _object(completion) if completion is not None else {}
    return ModelUsage(
        input_tokens=usage.get("prompt_tokens"),
        output_tokens=usage.get("completion_tokens"),
        total_tokens=usage.get("total_tokens"),
        cached_tokens=prompt.get("cached_tokens"),
        reasoning_tokens=completion.get("reasoning_tokens"),
    )


def normalize_response(content: bytes, expected_model: str) -> tuple[ModelResponse, str | None]:
    body = _json_object(content)
    if body.get("error") is not None:
        raise response_error(body)
    choices = body["choices"]
    if not isinstance(choices, list) or len(choices) != 1:
        raise ValueError("Expected a single completion choice")
    choice = _object(choices[0])
    finish = choice["finish_reason"]
    if choice.get("error") is not None or finish == "error":
        raise response_error(choice)
    if body["model"] != expected_model:
        raise ValueError("Unexpected resolved model")
    message = _object(choice["message"])
    if message.get("role") != "assistant" or not isinstance(finish, str):
        raise ValueError("Expected a completed assistant turn")
    raw_calls = message.get("tool_calls")
    if raw_calls is not None and (not isinstance(raw_calls, list) or len(raw_calls) > 64):
        raise ValueError("Invalid tool call batch")
    calls = tuple(_tool_call(call) for call in raw_calls or ())
    text = message.get("content")
    if text is None and finish == "content_filter":
        text = message.get("refusal")
    response = ModelResponse(
        response_id=body["id"],
        resolved_model=body["model"],
        text=text,
        tool_calls=calls,
        finish_reason=FinishReason(finish) if finish in FinishReason else FinishReason.UNKNOWN,
        usage=_usage(body.get("usage")),
    )
    if not (response.text or response.tool_calls):
        return response, None
    wire = translate_message(response.to_assistant_message())
    if calls:
        for target, source in zip(wire["tool_calls"], raw_calls, strict=True):
            target["function"]["arguments"] = source["function"]["arguments"]
    details = message.get("reasoning_details")
    if details is not None:
        if not isinstance(details, list) or not all(isinstance(row, dict) for row in details):
            raise ValueError("Invalid continuation metadata")
        wire["reasoning_details"] = details
    return response, _json(wire)
