"""Domain errors for simulator directory operations."""

from uuid import UUID

from ledgerbench.runs.enums import RunStatus


class SimulatorRecordNotFoundError(LookupError):
    def __init__(self, kind: str, run_id: UUID, record_id: UUID) -> None:
        super().__init__(f"{kind} {record_id} was not found in benchmark run {run_id}")


class DuplicateSimulatorRecordError(ValueError):
    def __init__(self, key: str, run_id: UUID) -> None:
        super().__init__(f"Duplicate {key} in benchmark run {run_id}")


class InvalidSimulatorRegistrationStatusError(ValueError):
    def __init__(self, run_id: UUID, status: RunStatus) -> None:
        super().__init__(
            f"Cannot register simulator records in benchmark run {run_id} in state {status}"
        )
