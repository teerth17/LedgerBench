"""Domain exceptions raised by benchmark run operations."""

from uuid import UUID

from ledgerbench.runs.enums import RunStatus


class BenchmarkRunNotFoundError(LookupError):
    def __init__(self, run_id: UUID) -> None:
        self.run_id = run_id
        super().__init__(f"Benchmark run {run_id} was not found")


class InvalidRunTransitionError(ValueError):
    def __init__(self, run_id: UUID, current: RunStatus, target: RunStatus) -> None:
        self.run_id = run_id
        self.current_status = current
        self.target_status = target
        super().__init__(f"Benchmark run {run_id} cannot transition from {current} to {target}")
