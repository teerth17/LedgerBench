"""Trusted transaction owner for run-scoped gateway calls."""

from collections.abc import Callable
from time import monotonic
from typing import Protocol

from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from ledgerbench.agent_tools import (
    ToolCall,
    ToolExecution,
    ToolExecutionContext,
    ToolFailure,
    ToolGateway,
    ToolRegistry,
)
from ledgerbench.execution_trace.recorder import TraceRecordingError
from ledgerbench.guardrails.approvals import ApprovalRequirements
from ledgerbench.runs.enums import RunStatus
from ledgerbench.runs.repository import BenchmarkRunRepository
from ledgerbench.scenarios.initialization_result import ScenarioInitializationResult


class ToolDeadlineExceeded(Exception):
    """The deadline elapsed before completion of an uncommitted operation."""


class ToolTransactionError(Exception):
    def __init__(self, *, outcome_unknown: bool = False) -> None:
        self.outcome_unknown = outcome_unknown
        super().__init__("The tool transaction could not be completed.")


class ToolExecutor(Protocol):
    @property
    def context(self) -> ToolExecutionContext: ...

    @property
    def registry(self) -> ToolRegistry: ...

    def is_running(self, *, source_sha256: str, deadline: float) -> bool: ...

    def execute(self, call: ToolCall, *, deadline: float) -> ToolExecution: ...


class _RejectedCall(Exception):
    def __init__(self, execution: ToolExecution) -> None:
        self.execution = execution


def _configure_deadline(session: Session, deadline: float) -> None:
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise ToolDeadlineExceeded()
    budget = f"{max(1, int(remaining * 1000))}ms"
    session.execute(
        text("SELECT set_config('statement_timeout', :budget, true)"), {"budget": budget}
    )


class GatewayToolExecutor:
    """Use one fresh PostgreSQL session and transaction per attempted gateway call."""

    def __init__(
        self,
        sessions: sessionmaker[Session],
        registry: ToolRegistry,
        initialized: ScenarioInitializationResult,
        *,
        approval: ApprovalRequirements | None = None,
    ) -> None:
        self._sessions = sessions
        self._registry = registry
        self._initialized = initialized
        self._approval = approval
        self._context = ToolExecutionContext.from_initialization(initialized, registry)

    @property
    def context(self) -> ToolExecutionContext:
        return self._context

    @property
    def registry(self) -> ToolRegistry:
        return self._registry

    def is_running(self, *, source_sha256: str, deadline: float) -> bool:
        with self._sessions() as session:
            _configure_deadline(session, deadline)
            run = BenchmarkRunRepository(session).get(self.context.run_id)
            initial = self._initialized
            return (
                run is not None
                and run.status is RunStatus.RUNNING
                and run.execution_mode == self.context.execution_mode
                and run.scenario_content_sha256 == self.context.content_sha256
                and run.scenario_source_sha256 == initial.source_sha256 == source_sha256
                and (run.scenario_key, run.scenario_version)
                == (initial.scenario_key, initial.scenario_version)
                and self.context.references.run_id == self.context.run_id
            )

    def execute(
        self,
        call: ToolCall,
        *,
        deadline: float,
        record_success: Callable[[Session, ToolExecution], None] | None = None,
    ) -> ToolExecution:
        committing = False
        try:
            with self._sessions() as session, session.begin():
                _configure_deadline(session, deadline)
                gateway = ToolGateway(session, self.registry, self.context)
                if monotonic() >= deadline:
                    raise ToolDeadlineExceeded()
                result = gateway.execute_agent(call, approval=self._approval)
                if isinstance(result.response, ToolFailure):
                    raise _RejectedCall(result)
                if record_success is not None:
                    try:
                        record_success(session, result)
                    except Exception:
                        raise TraceRecordingError() from None
                if monotonic() >= deadline:
                    raise ToolDeadlineExceeded()
                committing = True
            return result
        except _RejectedCall as error:
            return error.execution
        except (ToolDeadlineExceeded, TraceRecordingError):
            raise
        except Exception:
            if not committing and monotonic() >= deadline:
                raise ToolDeadlineExceeded() from None
            failure = ToolTransactionError(outcome_unknown=committing)
        raise failure
