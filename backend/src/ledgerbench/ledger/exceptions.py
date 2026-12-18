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


class InvalidJournalPostingError(ValueError):
    """A journal request or its persistence failed."""


class UnbalancedJournalTransactionError(InvalidJournalPostingError):
    """The posting does not have equal debit and credit totals."""


class InvalidJournalAccountError(InvalidJournalPostingError):
    """A posting account is unavailable in the requested run or currency."""


class InvalidRunPostingStatusError(InvalidJournalPostingError):
    def __init__(self, run_id: UUID, status: RunStatus) -> None:
        super().__init__(f"Cannot post a journal for benchmark run {run_id} in state {status}")


class JournalTransactionNotFoundError(LookupError):
    def __init__(self, run_id: UUID, transaction_id: UUID) -> None:
        super().__init__(
            f"Journal transaction {transaction_id} was not found in benchmark run {run_id}"
        )


class InvalidJournalReversalError(ValueError):
    """A reversal request is invalid."""


class JournalReversalNotAllowedError(InvalidJournalReversalError):
    """The original journal cannot be reversed."""


class JournalAlreadyReversedError(InvalidJournalReversalError):
    def __init__(self, transaction_id: UUID) -> None:
        super().__init__(f"Journal transaction {transaction_id} already has a full reversal")
