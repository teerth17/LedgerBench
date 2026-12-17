"""Benchmark run creation and lifecycle rules."""

from datetime import UTC, datetime
from uuid import UUID

from ledgerbench.runs.enums import TERMINAL_RUN_STATUSES, RunStatus
from ledgerbench.runs.exceptions import BenchmarkRunNotFoundError, InvalidRunTransitionError
from ledgerbench.runs.models import BenchmarkRun
from ledgerbench.runs.repository import BenchmarkRunRepository
from ledgerbench.runs.schemas import BenchmarkRunCreate

_INTERRUPTED = frozenset({RunStatus.FAILED, RunStatus.CANCELLED, RunStatus.TIMED_OUT})
_TRANSITIONS = {
    RunStatus.QUEUED: {RunStatus.INITIALIZING, RunStatus.CANCELLED},
    RunStatus.INITIALIZING: _INTERRUPTED | {RunStatus.RUNNING},
    RunStatus.RUNNING: _INTERRUPTED | {RunStatus.EVALUATING},
    RunStatus.EVALUATING: _INTERRUPTED | {RunStatus.COMPLETED},
}

_FAILURE_REASONS = {
    RunStatus.INITIALIZING: "initialization_failed",
    RunStatus.RUNNING: "execution_failed",
    RunStatus.EVALUATING: "evaluation_failed",
}


class BenchmarkRunService:
    """Manage independent runs without taking ownership of the transaction."""

    def __init__(self, repository: BenchmarkRunRepository) -> None:
        self._repository = repository

    def create(self, configuration: BenchmarkRunCreate) -> BenchmarkRun:
        configuration = BenchmarkRunCreate.model_validate(configuration)
        run = BenchmarkRun(**configuration.model_dump(), status=RunStatus.QUEUED)
        self._repository.add(run)
        return run

    def get(self, run_id: UUID) -> BenchmarkRun:
        run = self._repository.get(run_id)
        if run is None:
            raise BenchmarkRunNotFoundError(run_id)
        return run

    def transition(self, run_id: UUID, target: RunStatus) -> BenchmarkRun:
        target = RunStatus(target)
        run = self._repository.get_for_update(run_id)
        if run is None:
            raise BenchmarkRunNotFoundError(run_id)

        current = run.status
        if target not in _TRANSITIONS.get(current, ()):
            raise InvalidRunTransitionError(run_id, current, target)

        if target == RunStatus.INITIALIZING:
            run.started_at = max(datetime.now(UTC), run.created_at)
        if target in TERMINAL_RUN_STATUSES:
            run.completed_at = max(datetime.now(UTC), run.started_at or run.created_at)

        if target == RunStatus.FAILED:
            run.failure_reason = _FAILURE_REASONS[current]
        elif target == RunStatus.TIMED_OUT:
            run.failure_reason = "deadline_exceeded"

        run.status = target
        self._repository.flush()
        return run
