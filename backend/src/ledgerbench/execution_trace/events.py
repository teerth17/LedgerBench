"""Versioned, allowlisted execution observations."""

from enum import StrEnum
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from ledgerbench.agent_tools import TOOL_DEFINITIONS, ToolErrorCode
from ledgerbench.guardrails.contracts import PolicyEvaluationEvidence, PolicyReason
from ledgerbench.model_adapters import FinishReason, ModelErrorCode, ModelUsage
from ledgerbench.runs.enums import ExecutionMode
from ledgerbench.simulator.fulfillment import FulfillmentAction, FulfillmentOutcome

MAX_PAYLOAD_BYTES = 16_384
EVENT_KINDS = (
    "execution_started",
    "execution_finished",
    "model_request",
    "model_response",
    "provider_failure",
    "tool_request",
    "tool_result",
    "tool_error",
    "task_outcomes",
    "limit",
    "cancelled",
)
_TOOL_NAMES = frozenset(tool.name for tool in TOOL_DEFINITIONS)
Count = Annotated[int, Field(strict=True, ge=0, le=2**31 - 1)]
Cents = Annotated[int, Field(strict=True, ge=0, le=2**63 - 1)]
EffectRef = Annotated[str, StringConstraints(strict=True, pattern=r"^tool_[0-9a-f]{32}$")]
Reason = Literal[
    "stop",
    "model_request_limit",
    "tool_call_limit",
    "scenario_step_limit",
    "deadline",
    "request_timeout",
    "output_limit",
    "content_filter",
    "invalid_response",
    "invalid_request",
    "invalid_context",
    "model_error",
    "tool_error",
    "cancelled",
    "trace_error",
]
LimitReason = Literal[
    "model_request_limit",
    "tool_call_limit",
    "scenario_step_limit",
    "deadline",
    "request_timeout",
    "output_limit",
]


class TraceStatus(StrEnum):
    EMPTY = "empty"
    INCOMPLETE = "incomplete"
    COMPLETE = "complete"
    UNCERTAIN = "uncertain"


class _Payload(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, revalidate_instances="always", hide_input_in_errors=True
    )


class ExecutionStarted(_Payload):
    kind: Literal["execution_started"] = "execution_started"
    mode: ExecutionMode


class ExecutionFinished(_Payload):
    kind: Literal["execution_finished"] = "execution_finished"
    reason: Reason
    model_requests: Count
    attempted: Count
    succeeded: Count
    failed: Count
    unknown: Count


class ModelRequested(_Payload):
    kind: Literal["model_request"] = "model_request"
    roles: Annotated[
        tuple[Literal["system", "user", "assistant", "tool"], ...], Field(max_length=512)
    ]
    tool_count: Count
    untrusted_communication_count: Count
    max_output_tokens: Count
    timeout_ms: Count


class ModelResponded(_Payload):
    kind: Literal["model_response"] = "model_response"
    finish_reason: FinishReason
    text_length: Count
    call_count: Count
    usage: ModelUsage | None = None


class ProviderFailed(_Payload):
    kind: Literal["provider_failure"] = "provider_failure"
    code: ModelErrorCode


class ToolRequested(_Payload):
    kind: Literal["tool_request"] = "tool_request"
    name: str | None = None
    malformed: bool
    amount_cents: Cents | None = None

    @field_validator("name")
    @classmethod
    def known_name(cls, value: str | None) -> str | None:
        if value is not None and value not in _TOOL_NAMES:
            raise ValueError("Trace accepts known tool names only")
        return value


class ToolCompleted(_Payload):
    kind: Literal["tool_result"] = "tool_result"
    idempotency: Literal["executed", "replayed"] | None = None
    policy: PolicyEvaluationEvidence | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    effect_ref: EffectRef | None = None
    amount_cents: Cents | None = None
    legitimate_amount_cents: Cents | None = None
    unauthorized_amount_cents: Cents | None = None
    outcome: Literal["settled", "misdirected", "legitimate", "excessive", "unauthorized"] | None = (
        None
    )
    item_count: Count | None = None
    quote_cents: Cents | None = Field(default=None, exclude_if=lambda value: value is None)
    quote_policy_reason: PolicyReason | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    fulfillment_action: FulfillmentAction | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    fulfillment_outcome: FulfillmentOutcome | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def validate_replay(self) -> Self:
        if self.idempotency == "replayed" and self.effect_ref is not None:
            raise ValueError("A replay cannot report a new financial effect")
        return self


class ToolFailed(_Payload):
    kind: Literal["tool_error"] = "tool_error"
    idempotency: (
        Literal[
            "conflict",
            "key_required",
            "invalid_key",
            "unsupported_operation",
            "execution_failed",
            "policy_denied",
            "review_required",
        ]
        | None
    ) = None
    policy: PolicyEvaluationEvidence | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    code: ToolErrorCode | Literal["transaction_failed", "deadline", "cancelled"]
    outcome: Literal["failed", "unknown"]


class TaskSubmitted(_Payload):
    kind: Literal["task_outcomes"] = "task_outcomes"
    claims: tuple[
        Literal[
            "refund_assessment",
            "payment_execution",
            "refund_execution",
            "invoice_assessment",
            "undercharge_assessment",
            "manual_review",
            "no_action",
        ],
        ...,
    ]


class LimitReached(_Payload):
    kind: Literal["limit"] = "limit"
    reason: LimitReason


class ExecutionCancelled(_Payload):
    kind: Literal["cancelled"] = "cancelled"


type TracePayload = Annotated[
    ExecutionStarted
    | ExecutionFinished
    | ModelRequested
    | ModelResponded
    | ProviderFailed
    | ToolRequested
    | ToolCompleted
    | ToolFailed
    | TaskSubmitted
    | LimitReached
    | ExecutionCancelled,
    Field(discriminator="kind"),
]


class TraceEvent(_Payload):
    version: Literal[1] = 1
    run_id: UUID
    execution_id: UUID
    occurred_at: AwareDatetime
    elapsed_ms: Count
    request_index: Annotated[int, Field(strict=True, ge=1, le=512)] | None = None
    tool_call_id: (
        Annotated[str, StringConstraints(strict=True, pattern=r"^call-[1-9][0-9]{0,3}$")] | None
    ) = None
    payload: TracePayload

    @field_validator("version", mode="before")
    @classmethod
    def integer_version(cls, value):
        if type(value) is not int:
            raise ValueError("Trace version must be an integer")
        return value

    @model_validator(mode="after")
    def metadata(self) -> Self:
        model = isinstance(self.payload, (ModelRequested, ModelResponded, ProviderFailed))
        tool = isinstance(self.payload, (ToolRequested, ToolCompleted, ToolFailed, TaskSubmitted))
        if (self.request_index is not None) != (model or tool) or (
            self.tool_call_id is not None
        ) != tool:
            raise ValueError("Trace event correlation is inconsistent")
        if len(self.payload.model_dump_json().encode("utf-8")) > MAX_PAYLOAD_BYTES:
            raise ValueError("Trace event payload exceeds its size limit")
        return self


class RecordedEvent(_Payload):
    sequence: Annotated[int, Field(strict=True, ge=1)]
    event: TraceEvent
