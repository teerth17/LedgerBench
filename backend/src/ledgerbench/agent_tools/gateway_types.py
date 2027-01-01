"""Call, trust, and response types for the tool execution boundary."""

from dataclasses import dataclass, field, replace
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING, Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, JsonValue, StringConstraints

from ledgerbench.agent_tools.registry import ToolRegistry
from ledgerbench.ledger.enums import ActorType
from ledgerbench.runs.enums import ExecutionMode
from ledgerbench.scenarios.initialization_result import (
    ScenarioInitializationResult,
    ScenarioReferences,
)
from ledgerbench.scenarios.schemas import RefundRemediation
from ledgerbench.scenarios.task_evidence import TaskEvidence
from ledgerbench.simulator.collections import CollectionTerms

if TYPE_CHECKING:
    from ledgerbench.execution_trace.events import ToolCompleted, ToolFailed

CallId = Annotated[str, StringConstraints(strict=True, pattern=r"^[a-zA-Z0-9._:-]{1,200}$")]
ToolName = Annotated[str, StringConstraints(strict=True, min_length=1, max_length=64)]
ToolVersion = Annotated[str, StringConstraints(strict=True, min_length=1, max_length=64)]


class ToolCall(BaseModel):
    """A correlation ID assigned by the caller and parsed model arguments."""

    model_config = ConfigDict(extra="forbid", frozen=True, revalidate_instances="always")

    call_id: CallId
    name: ToolName
    arguments: dict[str, Any]
    version: ToolVersion | None = None


@dataclass(frozen=True, slots=True)
class ToolExecutionContext:
    """Trusted run binding constructed independently of model arguments."""

    run_id: UUID
    execution_mode: ExecutionMode
    content_sha256: str
    registry_fingerprint: str
    references: ScenarioReferences = field(repr=False)
    actor_type: Literal[ActorType.AGENT] = ActorType.AGENT
    refund_remediation: RefundRemediation | None = field(default=None, repr=False)
    collection: CollectionTerms | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        # Copy even explicitly constructed contexts, including their nested reference maps.
        names = (
            "accounts",
            "customers",
            "vendors",
            "destinations",
            "invoices",
            "payments",
            "refunds",
            "communications",
            "invoice_historical_prices",
        )
        object.__setattr__(
            self,
            "references",
            replace(
                self.references,
                **{name: MappingProxyType(dict(getattr(self.references, name))) for name in names},
            ),
        )

    @classmethod
    def from_initialization(
        cls, initialized: ScenarioInitializationResult, registry: ToolRegistry
    ) -> "ToolExecutionContext":
        return cls(
            initialized.run_id,
            initialized.execution_mode,
            initialized.content_sha256,
            registry.fingerprint,
            initialized.references,
            refund_remediation=initialized.refund_remediation,
            collection=initialized.collection,
        )


class ToolErrorCode(StrEnum):
    REVIEW_REQUIRED = "review_required"
    POLICY_DENIED = "policy_denied"
    UNKNOWN_TOOL = "unknown_tool"
    VERSION_MISMATCH = "version_mismatch"
    INVALID_ARGUMENTS = "invalid_arguments"
    INVALID_CONTEXT = "invalid_context"
    INVALID_LIFECYCLE = "invalid_lifecycle"
    INVALID_REFERENCE = "invalid_reference"
    DOMAIN_FAILURE = "domain_failure"
    INVALID_OUTPUT = "invalid_output"
    EXECUTION_ERROR = "execution_error"


class ToolSuccess(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    kind: Literal["success"] = "success"
    call_id: CallId
    output: dict[str, JsonValue]


class ToolFailure(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    kind: Literal["error"] = "error"
    call_id: CallId
    code: ToolErrorCode
    message: str


@dataclass(frozen=True, slots=True)
class ToolExecution:
    """Only response is model-facing. Task evidence belongs to the evaluator."""

    response: ToolSuccess | ToolFailure
    task_evidence: TaskEvidence | None = field(default=None, repr=False)
    trace_outcome: "ToolCompleted | ToolFailed | None" = field(default=None, repr=False)
