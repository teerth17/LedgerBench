"""Domain errors for run-owned ledger accounts."""

from uuid import UUID

from ledgerbench.runs.enums import RunStatus


class LedgerAccountNotFoundError(LookupError):
    def __init__(self, run_id: UUID, account: UUID | str) -> None:
        super().__init__(f"Ledger account {account} was not found in benchmark run {run_id}")


class ChartOfAccountsConflictError(ValueError):
    def __init__(self, run_id: UUID, code: str) -> None:
        super().__init__(f"Account {code} in benchmark run {run_id} conflicts with its default")


class InvalidAccountConfigurationError(ValueError):
    """Account configuration violates chart rules."""


class InvalidRunAccountInitializationError(ValueError):
    def __init__(self, run_id: UUID, status: RunStatus) -> None:
        super().__init__(
            f"Cannot initialize the chart for benchmark run {run_id} in state {status}"
        )
