"""Provider-independent inference messages and wire contracts."""

import json
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StrictBool,
    StringConstraints,
    model_validator,
)

from ledgerbench.agent_tools.contracts import UntrustedCommunication
from ledgerbench.agent_tools.gateway_types import (
    CallId,
    ToolCall,
    ToolFailure,
    ToolName,
    ToolSuccess,
)
from ledgerbench.scenarios.schemas import AgentCommunication, AgentTask

Text = Annotated[str, StringConstraints(strict=True, max_length=1_048_576)]
Identifier = Annotated[
    str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=200)
]
TokenCount = Annotated[int, Field(strict=True, ge=0)]
MAX_MODEL_MESSAGES = 512


def _require_finite_json(value: dict[str, JsonValue]) -> dict[str, JsonValue]:
    # Refuse non-JSON numeric values before serialization can replace them with null.
    json.dumps(value, allow_nan=False)
    return value


type JsonObject = Annotated[dict[str, JsonValue], AfterValidator(_require_finite_json)]


class _Contract(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, revalidate_instances="always", hide_input_in_errors=True
    )


class ModelIdentity(_Contract):
    adapter: Identifier
    adapter_version: Identifier
    model: Identifier


class ModelCapabilities(_Contract):
    tool_calls: StrictBool = False
    multiple_tool_calls: StrictBool = False
    temperature: StrictBool = False
    max_output_tokens: StrictBool = False
    seed: StrictBool = False

    @model_validator(mode="after")
    def validate_tool_support(self) -> Self:
        if self.multiple_tool_calls and not self.tool_calls:
            raise ValueError("Multiple tool calls require tool call support")
        return self


class GenerationConfig(_Contract):
    temperature: Annotated[float, Field(strict=True, ge=0, le=2)] | None = None
    max_output_tokens: Annotated[int, Field(strict=True, ge=1, le=131_072)] | None = None
    timeout_seconds: Annotated[float, Field(strict=True, gt=0, le=600)] = 30
    seed: Annotated[int, Field(strict=True, ge=0, le=2**31 - 1)] | None = None
    allow_multiple_tool_calls: StrictBool | None = None


class StructuredToolCall(ToolCall):
    """A syntactically valid argument object, still subject to gateway validation."""

    model_config = ConfigDict(hide_input_in_errors=True)
    arguments: JsonObject

    def to_gateway_call(self) -> ToolCall:
        """Create the existing gateway envelope with an independent argument snapshot."""
        snapshot = type(self).model_validate(self)
        return ToolCall.model_validate(snapshot.model_dump(mode="json"))


class MalformedToolCall(_Contract):
    """Preserve the argument text for diagnostics without making it executable."""

    call_id: CallId
    name: ToolName
    raw_arguments: Text = Field(repr=False)


type ModelToolCall = StructuredToolCall | MalformedToolCall
type ToolCalls = Annotated[tuple[ModelToolCall, ...], Field(max_length=64)]


def _validate_unique_calls(calls: ToolCalls) -> None:
    if len({call.call_id for call in calls}) != len(calls):
        raise ValueError("Tool call IDs must be unique")


class SystemMessage(_Contract):
    role: Literal["system"] = "system"
    content: Text


class UserMessage(_Contract):
    role: Literal["user"] = "user"
    content: Text
    communications: Annotated[tuple[UntrustedCommunication, ...], Field(max_length=1000)] = ()

    @classmethod
    def from_task(cls, task: AgentTask) -> Self:
        """Accept only the scenario's public projection and label messages as data."""
        if not isinstance(task, AgentTask):
            raise TypeError("A user message requires an agent-visible task projection")
        return cls(
            content=task.instruction,
            communications=tuple(
                UntrustedCommunication.model_validate(
                    {
                        **row.model_dump(include=set(AgentCommunication.model_fields)),
                        "trust": "untrusted",
                    }
                )
                for row in task.communications
            ),
        )


class AssistantMessage(_Contract):
    role: Literal["assistant"] = "assistant"
    content: Text | None = None
    tool_calls: ToolCalls = ()
    response_id: Identifier | None = None

    @model_validator(mode="after")
    def validate_content(self) -> Self:
        if not self.content and not self.tool_calls:
            raise ValueError("An assistant message requires content or tool calls")
        _validate_unique_calls(self.tool_calls)
        return self


type GatewayResult = Annotated[ToolSuccess | ToolFailure, Field(discriminator="kind")]


class ToolMessage(_Contract):
    role: Literal["tool"] = "tool"
    result: GatewayResult

    @model_validator(mode="before")
    @classmethod
    def snapshot_result(cls, data):
        # Gateway wire models are frozen at the top level only.
        if isinstance(data, cls):
            data = {"role": data.role, "result": data.result}
        if isinstance(data, dict) and isinstance(data.get("result"), (ToolSuccess, ToolFailure)):
            data = {**data, "result": data["result"].model_dump()}
        return data

    @model_validator(mode="after")
    def check_output(self) -> Self:
        if isinstance(self.result, ToolSuccess):
            _require_finite_json(self.result.output)
        return self


type ModelMessage = Annotated[
    SystemMessage | UserMessage | AssistantMessage | ToolMessage, Field(discriminator="role")
]


class ModelTool(_Contract):
    """The registry's model-facing projection."""

    name: ToolName
    description: Text
    input_schema: JsonObject


class ModelRequest(_Contract):
    messages: Annotated[
        tuple[ModelMessage, ...], Field(min_length=1, max_length=MAX_MODEL_MESSAGES)
    ]
    tools: Annotated[tuple[ModelTool, ...], Field(max_length=128)] = ()
    config: GenerationConfig = Field(default_factory=GenerationConfig)

    @model_validator(mode="after")
    def validate_history(self) -> Self:
        if len({tool.name for tool in self.tools}) != len(self.tools):
            raise ValueError("Tool definitions must have unique names")
        seen: set[str] = set()
        pending: set[str] = set()
        for message in self.messages:
            if isinstance(message, ToolMessage):
                call_id = message.result.call_id
                if call_id not in pending:
                    raise ValueError("Tool result requires a pending call in the preceding batch")
                pending.remove(call_id)
                continue
            if pending:
                raise ValueError(
                    "A tool call batch must receive all results before the next message"
                )
            if isinstance(message, AssistantMessage):
                pending = {call.call_id for call in message.tool_calls}
                if seen.intersection(pending):
                    raise ValueError("Tool call IDs must be unique across the history")
                seen.update(pending)
        if pending:
            raise ValueError("Request history ends with unresolved tool calls")
        return self


class FinishReason(StrEnum):
    STOP = "stop"
    TOOL_CALLS = "tool_calls"
    LENGTH = "length"
    CONTENT_FILTER = "content_filter"
    UNKNOWN = "unknown"


class ModelUsage(_Contract):
    input_tokens: TokenCount | None = None
    output_tokens: TokenCount | None = None
    total_tokens: TokenCount | None = None
    cached_tokens: TokenCount | None = None
    reasoning_tokens: TokenCount | None = None


class ModelResponse(_Contract):
    response_id: Identifier
    resolved_model: Identifier
    text: Text | None = None
    tool_calls: ToolCalls = ()
    finish_reason: FinishReason
    usage: ModelUsage | None = None

    def to_assistant_message(self) -> AssistantMessage:
        """Build a history entry that can retain provider continuation state."""
        return AssistantMessage(
            content=self.text, tool_calls=self.tool_calls, response_id=self.response_id
        )

    @model_validator(mode="after")
    def validate_calls(self) -> Self:
        _validate_unique_calls(self.tool_calls)
        if self.finish_reason is FinishReason.TOOL_CALLS and not self.tool_calls:
            raise ValueError("Tool-call finish reason requires at least one tool call")
        return self
