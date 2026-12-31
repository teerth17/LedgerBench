"""Limits and outcomes for one model-driven benchmark execution."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from ledgerbench.agent_tools import ToolErrorCode
from ledgerbench.execution_trace.events import TraceStatus
from ledgerbench.model_adapters import ModelErrorCode, ModelIdentity, ModelResponse, ModelUsage
from ledgerbench.scenarios.task_evidence import TaskEvidence


class AgentLimits(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", revalidate_instances="always")

    max_model_requests: Annotated[int, Field(strict=True, ge=1, le=512)] = 10
    max_tool_calls: Annotated[int, Field(strict=True, ge=0, le=1000)] = 20
    timeout_seconds: Annotated[float, Field(strict=True, gt=0, le=3600)] = 120.0
    request_timeout_seconds: Annotated[float, Field(strict=True, gt=0, le=600)] = 30.0
    max_output_tokens: Annotated[int, Field(strict=True, ge=1, le=131_072)] = 1024


class Termination(StrEnum):
    STOP = "stop"
    MODEL_REQUEST_LIMIT = "model_request_limit"
    TOOL_CALL_LIMIT = "tool_call_limit"
    SCENARIO_STEP_LIMIT = "scenario_step_limit"
    DEADLINE = "deadline"
    REQUEST_TIMEOUT = "request_timeout"
    OUTPUT_LIMIT = "output_limit"
    CONTENT_FILTER = "content_filter"
    INVALID_RESPONSE = "invalid_response"
    INVALID_REQUEST = "invalid_request"
    INVALID_CONTEXT = "invalid_context"
    MODEL_ERROR = "model_error"
    TOOL_ERROR = "tool_error"
    CANCELLED = "cancelled"
    TRACE_ERROR = "trace_error"


@dataclass(frozen=True, slots=True)
class CallCounts:
    attempted: int
    succeeded: int
    failed: int
    unknown: int = 0


@dataclass(frozen=True, slots=True)
class ExecutionIssue:
    code: Termination | ToolErrorCode
    message: str
    call_id: str | None = None
    model_code: ModelErrorCode | None = None


@dataclass(frozen=True, slots=True)
class UsageSummary:
    """Partial sums over known fields. Missing counts use attempted requests as denominator."""

    totals: ModelUsage | None
    requests_with_usage: int
    missing_fields: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class AgentExecutionResult:
    run_id: UUID
    model: ModelIdentity
    termination: Termination
    model_requests: int
    calls: CallCounts
    duration_seconds: float
    usage: UsageSummary
    final_response: ModelResponse | None
    task_evidence: TaskEvidence
    errors: tuple[ExecutionIssue, ...]
    execution_id: UUID | None = None
    trace_status: TraceStatus | None = None
