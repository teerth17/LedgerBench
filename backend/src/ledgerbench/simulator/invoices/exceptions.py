"""Domain errors for invoice operations."""

from uuid import UUID

from ledgerbench.runs.enums import RunStatus


class InvoiceNotFoundError(LookupError):
    def __init__(self, run_id: UUID, identifier: UUID | str) -> None:
        super().__init__(f"Invoice {identifier} was not found in benchmark run {run_id}")


class DuplicateInvoiceNumberError(ValueError):
    def __init__(self, run_id: UUID) -> None:
        super().__init__(f"Duplicate invoice number in benchmark run {run_id}")


class InvalidInvoiceRunStatusError(ValueError):
    def __init__(self, run_id: UUID, status: RunStatus) -> None:
        super().__init__(f"Cannot write invoices for benchmark run {run_id} in state {status}")


class InvalidInvoicePartyError(ValueError):
    """The invoice party must exist in the run and be active."""


class InvoiceAlreadyIssuedError(ValueError):
    """The invoice is already open."""
