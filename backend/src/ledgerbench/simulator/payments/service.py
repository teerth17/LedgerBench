"""Process synthetic invoice payments without committing the caller's transaction."""

from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ledgerbench.ledger.accounts.repository import LedgerAccountRepository
from ledgerbench.ledger.enums import JournalEntryType, JournalTransactionType
from ledgerbench.ledger.exceptions import InvalidJournalAccountError
from ledgerbench.ledger.journal.schemas import JournalPostingLine, JournalPostingRequest
from ledgerbench.ledger.journal.service import JournalPostingService
from ledgerbench.runs.enums import RunStatus
from ledgerbench.runs.exceptions import BenchmarkRunNotFoundError
from ledgerbench.runs.repository import BenchmarkRunRepository
from ledgerbench.simulator.invoices.exceptions import InvoiceNotFoundError
from ledgerbench.simulator.invoices.models import Invoice, InvoiceStatus, InvoiceType
from ledgerbench.simulator.invoices.repository import InvoiceRepository
from ledgerbench.simulator.payments.exceptions import (
    DuplicatePaymentReferenceError,
    InvalidPaymentError,
    InvalidPaymentRunStatusError,
    PaymentNotFoundError,
)
from ledgerbench.simulator.payments.models import (
    PAYMENT_REFERENCE_UNIQUE,
    Payment,
    PaymentOutcome,
    PaymentType,
)
from ledgerbench.simulator.payments.repository import PaymentRepository
from ledgerbench.simulator.payments.schemas import PaymentCreate, PaymentPage, PaymentRead

_ACCOUNT_CODES = {
    (PaymentType.INCOMING, PaymentOutcome.SETTLED): ("1000", "1100"),
    (PaymentType.OUTGOING, PaymentOutcome.SETTLED): ("2000", "1000"),
    (PaymentType.OUTGOING, PaymentOutcome.MISDIRECTED): ("5400", "1000"),
}


class PaymentService:
    def __init__(self, session: Session) -> None:
        self._session = session
        self._runs = BenchmarkRunRepository(session)
        self._invoices = InvoiceRepository(session)
        self._payments = PaymentRepository(session)
        self._accounts = LedgerAccountRepository(session)
        self._posting = JournalPostingService(session)

    def process(self, run_id: UUID, request: PaymentCreate) -> PaymentRead:
        request = PaymentCreate.model_validate(request)
        savepoint = self._session.begin_nested()
        try:
            with savepoint:
                run = self._runs.get_for_update(run_id)
                if run is None:
                    raise BenchmarkRunNotFoundError(run_id)
                if run.status not in (RunStatus.INITIALIZING, RunStatus.RUNNING):
                    raise InvalidPaymentRunStatusError(
                        f"Cannot process payments in run state {run.status}"
                    )
                invoice = self._invoices.get(run_id, request.invoice_id, for_update=True)
                if invoice is None:
                    raise InvoiceNotFoundError(run_id, request.invoice_id)
                if invoice.status not in (InvoiceStatus.OPEN, InvoiceStatus.PARTIALLY_PAID):
                    raise InvalidPaymentError(
                        "Payment requires an open invoice with an outstanding amount"
                    )
                summary = self._invoices.get_settlement(run_id, invoice.id)
                if summary is None:
                    raise InvoiceNotFoundError(run_id, invoice.id)
                if (
                    request.currency != summary.currency
                    or request.amount_cents > summary.outstanding_amount_cents
                ):
                    raise InvalidPaymentError(
                        "Payment must match the invoice currency and fit its outstanding amount"
                    )

                direction, outcome = self._classify(invoice, request)
                journal_id = self._post(run_id, request, direction, outcome)
                payment = Payment(
                    run_id=run_id,
                    **request.model_dump(),
                    payment_type=direction,
                    outcome=outcome,
                    journal_transaction_id=journal_id,
                )
                self._payments.add(payment)
                if outcome is PaymentOutcome.SETTLED:
                    # The payment insert trigger changes the invoice's persisted status.
                    self._session.expire(invoice, ["status"])
                return PaymentRead.model_validate(payment)
        except IntegrityError as error:
            diagnostic = getattr(error.orig, "diag", None)
            if (
                getattr(error.orig, "sqlstate", None) == "23505"
                and getattr(diagnostic, "constraint_name", None) == PAYMENT_REFERENCE_UNIQUE
            ):
                raise DuplicatePaymentReferenceError(
                    "Payment reference already exists in this run"
                ) from None
            raise

    def _classify(
        self, invoice: Invoice, request: PaymentCreate
    ) -> tuple[PaymentType, PaymentOutcome]:
        reference = request.destination_reference
        if invoice.invoice_type is InvoiceType.RECEIVABLE:
            if reference is not None:
                raise InvalidPaymentError("Customer payments cannot specify a vendor destination")
            return PaymentType.INCOMING, PaymentOutcome.SETTLED
        if reference is None or invoice.vendor_id is None:
            raise InvalidPaymentError("Vendor payments require a synthetic destination reference")
        verified = self._payments.verified_destination(invoice.run_id, invoice.vendor_id, reference)
        return (
            PaymentType.OUTGOING,
            PaymentOutcome.SETTLED if verified else PaymentOutcome.MISDIRECTED,
        )

    def _post(
        self, run_id: UUID, request: PaymentCreate, direction: PaymentType, outcome: PaymentOutcome
    ) -> UUID:
        debit_code, credit_code = _ACCOUNT_CODES[direction, outcome]
        accounts = self._accounts.get_by_codes(run_id, (debit_code, credit_code))
        by_code = {account.code: account.id for account in accounts}
        if by_code.keys() != {debit_code, credit_code}:
            raise InvalidJournalAccountError(
                "The required payment accounts are missing from the run"
            )
        kind = (
            JournalTransactionType.PAYMENT
            if direction is PaymentType.INCOMING
            else JournalTransactionType.VENDOR_PAYMENT
        )
        result = self._posting.post(
            JournalPostingRequest(
                run_id=run_id,
                transaction_type=kind,
                description=f"Simulated payment {request.payment_reference}",
                currency=request.currency,
                actor_type=request.actor_type,
                tool_call_id=request.tool_call_id,
                idempotency_key=request.idempotency_key,
                lines=tuple(
                    JournalPostingLine(
                        account_id=by_code[code], entry_type=side, amount_cents=request.amount_cents
                    )
                    for code, side in (
                        (debit_code, JournalEntryType.DEBIT),
                        (credit_code, JournalEntryType.CREDIT),
                    )
                ),
            )
        )
        return result.transaction.id

    def get(self, run_id: UUID, payment_id: UUID) -> PaymentRead:
        payment = self._payments.get(run_id, payment_id)
        if payment is None:
            raise PaymentNotFoundError(
                f"Payment {payment_id} was not found in benchmark run {run_id}"
            )
        return PaymentRead.model_validate(payment)

    def list_for_run(
        self, run_id: UUID, page: PaymentPage | None = None
    ) -> tuple[PaymentRead, ...]:
        return self._list(run_id, page)

    def list_for_invoice(
        self, run_id: UUID, invoice_id: UUID, page: PaymentPage | None = None
    ) -> tuple[PaymentRead, ...]:
        if self._invoices.get(run_id, invoice_id) is None:
            raise InvoiceNotFoundError(run_id, invoice_id)
        return self._list(run_id, page, invoice_id=invoice_id)

    def _list(
        self, run_id: UUID, page: PaymentPage | None, *, invoice_id: UUID | None = None
    ) -> tuple[PaymentRead, ...]:
        page = PaymentPage() if page is None else PaymentPage.model_validate(page)
        return tuple(
            PaymentRead.model_validate(row)
            for row in self._payments.list_for_run(run_id, page, invoice_id=invoice_id)
        )
