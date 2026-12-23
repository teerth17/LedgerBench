"""Create and issue invoices through caller-owned transactions."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ledgerbench.ledger.accounts.repository import LedgerAccountRepository
from ledgerbench.ledger.enums import ActorType, JournalEntryType, JournalTransactionType
from ledgerbench.ledger.exceptions import InvalidJournalAccountError
from ledgerbench.ledger.journal.schemas import JournalPostingLine, JournalPostingRequest
from ledgerbench.ledger.journal.service import JournalPostingService
from ledgerbench.runs.enums import RunStatus
from ledgerbench.runs.exceptions import BenchmarkRunNotFoundError
from ledgerbench.runs.repository import BenchmarkRunRepository
from ledgerbench.simulator.invoices.exceptions import (
    DuplicateInvoiceNumberError,
    InvalidInvoicePartyError,
    InvalidInvoiceRunStatusError,
    InvoiceAlreadyIssuedError,
    InvoiceNotFoundError,
)
from ledgerbench.simulator.invoices.models import (
    INVOICE_NUMBER_UNIQUE,
    Invoice,
    InvoiceStatus,
    InvoiceType,
)
from ledgerbench.simulator.invoices.repository import InvoiceRepository
from ledgerbench.simulator.invoices.schemas import (
    InvoiceCreate,
    InvoiceQuery,
    InvoiceRead,
    InvoiceSettlement,
)
from ledgerbench.simulator.models import Customer, PartyStatus, Vendor

# Debit and credit account codes for the default chart.
_ISSUANCE_ACCOUNTS = {
    InvoiceType.RECEIVABLE: ("1100", "4000"),
    InvoiceType.PAYABLE: ("5000", "2000"),
}


class InvoiceService:
    def __init__(self, session: Session) -> None:
        self._session = session
        self._runs = BenchmarkRunRepository(session)
        self._invoices = InvoiceRepository(session)
        self._accounts = LedgerAccountRepository(session)
        self._posting = JournalPostingService(session)

    def create_draft(self, run_id: UUID, request: InvoiceCreate) -> InvoiceRead:
        request = InvoiceCreate.model_validate(request)
        savepoint = self._session.begin_nested()
        try:
            with savepoint:
                self._lock_eligible_run(run_id)
                self._require_active_party(run_id, request)
                invoice = Invoice(run_id=run_id, **request.model_dump())
                self._invoices.add(invoice)
                self._invoices.flush()
                return InvoiceRead.model_validate(invoice)
        except IntegrityError as error:
            diagnostic = getattr(error.orig, "diag", None)
            if (
                getattr(error.orig, "sqlstate", None) == "23505"
                and getattr(diagnostic, "constraint_name", None) == INVOICE_NUMBER_UNIQUE
            ):
                raise DuplicateInvoiceNumberError(run_id) from None
            raise

    def issue(self, run_id: UUID, invoice_id: UUID) -> InvoiceRead:
        # The outer savepoint owns both the posting service's savepoint and the invoice update.
        with self._session.begin_nested():
            self._lock_eligible_run(run_id)
            invoice = self._invoices.get(run_id, invoice_id, for_update=True)
            if invoice is None:
                raise InvoiceNotFoundError(run_id, invoice_id)
            if invoice.status is not InvoiceStatus.DRAFT:
                raise InvoiceAlreadyIssuedError(f"Invoice {invoice_id} is already issued")
            self._require_active_party(run_id, invoice)

            debit_code, credit_code = _ISSUANCE_ACCOUNTS[invoice.invoice_type]
            accounts = self._accounts.get_by_codes(run_id, (debit_code, credit_code))
            by_code = {account.code: account.id for account in accounts}
            if by_code.keys() != {debit_code, credit_code}:
                raise InvalidJournalAccountError(
                    "The required invoice accounts are missing from the run"
                )
            result = self._posting.post(
                JournalPostingRequest(
                    run_id=run_id,
                    transaction_type=JournalTransactionType.INVOICE,
                    description=invoice.description,
                    currency=invoice.currency,
                    actor_type=ActorType.SYSTEM,
                    lines=(
                        JournalPostingLine(
                            account_id=by_code[debit_code],
                            entry_type=JournalEntryType.DEBIT,
                            amount_cents=invoice.amount_cents,
                        ),
                        JournalPostingLine(
                            account_id=by_code[credit_code],
                            entry_type=JournalEntryType.CREDIT,
                            amount_cents=invoice.amount_cents,
                        ),
                    ),
                )
            )
            invoice.status = InvoiceStatus.OPEN
            invoice.issued_at = result.transaction.created_at
            invoice.journal_transaction_id = result.transaction.id
            self._invoices.flush()
            return InvoiceRead.model_validate(invoice)

    def get(self, run_id: UUID, invoice_id: UUID) -> InvoiceRead:
        invoice = self._invoices.get(run_id, invoice_id)
        if invoice is None:
            raise InvoiceNotFoundError(run_id, invoice_id)
        return InvoiceRead.model_validate(invoice)

    def get_by_number(self, run_id: UUID, invoice_number: str) -> InvoiceRead:
        invoice = self._invoices.get_by_number(run_id, invoice_number.strip())
        if invoice is None:
            raise InvoiceNotFoundError(run_id, invoice_number)
        return InvoiceRead.model_validate(invoice)

    def get_settlement(self, run_id: UUID, invoice_id: UUID) -> InvoiceSettlement:
        summary = self._invoices.get_settlement(run_id, invoice_id)
        if summary is None:
            raise InvoiceNotFoundError(run_id, invoice_id)
        return summary

    def list_for_run(
        self, run_id: UUID, filters: InvoiceQuery | None = None
    ) -> tuple[InvoiceRead, ...]:
        filters = InvoiceQuery() if filters is None else InvoiceQuery.model_validate(filters)
        return tuple(
            InvoiceRead.model_validate(invoice)
            for invoice in self._invoices.list_for_run(run_id, filters)
        )

    def _lock_eligible_run(self, run_id: UUID) -> None:
        run = self._runs.get_for_update(run_id)
        if run is None:
            raise BenchmarkRunNotFoundError(run_id)
        if run.status not in (RunStatus.INITIALIZING, RunStatus.RUNNING):
            raise InvalidInvoiceRunStatusError(run_id, run.status)

    def _require_active_party(self, run_id: UUID, invoice: InvoiceCreate | Invoice) -> None:
        if invoice.invoice_type is InvoiceType.RECEIVABLE:
            party, party_id = Customer, invoice.customer_id
        else:
            party, party_id = Vendor, invoice.vendor_id
        # Read the database value and hold a share lock against changes to party status.
        query = (
            select(party.status)
            .where(party.run_id == run_id, party.id == party_id)
            .with_for_update(read=True)
        )
        if self._session.scalar(query) is not PartyStatus.ACTIVE:
            raise InvalidInvoicePartyError("The invoice requires an active party in the same run")
