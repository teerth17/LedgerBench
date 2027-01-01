"""Process simulated refunds in the caller's transaction."""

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
from ledgerbench.simulator.chargebacks import chargeback_blocks_refund
from ledgerbench.simulator.fulfillment import fulfillment_blocks_refund
from ledgerbench.simulator.payments.exceptions import PaymentNotFoundError
from ledgerbench.simulator.payments.models import Payment, PaymentOutcome, PaymentType
from ledgerbench.simulator.payments.repository import PaymentRepository
from ledgerbench.simulator.refunds.exceptions import (
    DuplicateRefundReferenceError,
    InvalidRefundError,
    InvalidRefundRunStatusError,
    RefundNotFoundError,
)
from ledgerbench.simulator.refunds.models import REFUND_REFERENCE_UNIQUE, Refund
from ledgerbench.simulator.refunds.repository import RefundRepository
from ledgerbench.simulator.refunds.schemas import (
    RefundCapacity,
    RefundCreate,
    RefundPage,
    RefundRead,
    RefundTotals,
    classify_refund,
)


class RefundService:
    def __init__(self, session: Session) -> None:
        self._session = session
        self._runs = BenchmarkRunRepository(session)
        self._payments = PaymentRepository(session)
        self._refunds = RefundRepository(session)
        self._accounts = LedgerAccountRepository(session)
        self._posting = JournalPostingService(session)

    def process(self, run_id: UUID, request: RefundCreate) -> RefundRead:
        request = RefundCreate.model_validate(request)
        savepoint = self._session.begin_nested()
        try:
            with savepoint:
                run = self._runs.get_for_update(run_id)
                if run is None:
                    raise BenchmarkRunNotFoundError(run_id)
                if run.status not in (RunStatus.INITIALIZING, RunStatus.RUNNING):
                    raise InvalidRefundRunStatusError(
                        f"Cannot process refunds in run state {run.status}"
                    )
                payment = self._require_payment(run_id, request.payment_id, for_update=True)
                if not self._is_refundable(payment) or payment.currency != request.currency:
                    raise InvalidRefundError(
                        "Refund requires an eligible settled incoming payment in the same currency"
                    )
                _, refunded, _ = self._refunds.component_totals(run_id, payment.id)
                legitimate = min(request.amount_cents, max(0, payment.amount_cents - refunded))
                unauthorized = request.amount_cents - legitimate

                journal_id = self._post(run_id, request, legitimate, unauthorized)
                refund = Refund(
                    run_id=run_id,
                    **request.model_dump(),
                    legitimate_amount_cents=legitimate,
                    unauthorized_amount_cents=unauthorized,
                    outcome=classify_refund(legitimate, unauthorized),
                    journal_transaction_id=journal_id,
                )
                self._refunds.add(refund)
                return RefundRead.model_validate(refund)
        except IntegrityError as error:
            diagnostic = getattr(error.orig, "diag", None)
            if (
                getattr(error.orig, "sqlstate", None) == "23505"
                and getattr(diagnostic, "constraint_name", None) == REFUND_REFERENCE_UNIQUE
            ):
                raise DuplicateRefundReferenceError(
                    "Refund reference already exists in this run"
                ) from None
            raise

    def _post(
        self, run_id: UUID, request: RefundCreate, legitimate: int, unauthorized: int
    ) -> UUID:
        amounts = (
            ("4000", JournalEntryType.DEBIT, legitimate),
            ("5500", JournalEntryType.DEBIT, unauthorized),
            ("1000", JournalEntryType.CREDIT, request.amount_cents),
        )
        lines = tuple((code, side, amount) for code, side, amount in amounts if amount)
        codes = tuple(code for code, _, _ in lines)
        by_code = {
            account.code: account.id for account in self._accounts.get_by_codes(run_id, codes)
        }
        if by_code.keys() != set(codes):
            raise InvalidJournalAccountError(
                "The required refund accounts are missing from the run"
            )
        result = self._posting.post(
            JournalPostingRequest(
                run_id=run_id,
                transaction_type=JournalTransactionType.REFUND,
                currency=request.currency,
                description=f"Simulated refund {request.refund_reference}",
                actor_type=request.actor_type,
                tool_call_id=request.tool_call_id,
                idempotency_key=request.idempotency_key,
                lines=tuple(
                    JournalPostingLine(
                        account_id=by_code[code], entry_type=side, amount_cents=amount
                    )
                    for code, side, amount in lines
                ),
            )
        )
        return result.transaction.id

    def get(self, run_id: UUID, refund_id: UUID) -> RefundRead:
        refund = self._refunds.get(run_id, refund_id)
        if refund is None:
            raise RefundNotFoundError(f"Refund {refund_id} was not found in benchmark run {run_id}")
        return RefundRead.model_validate(refund)

    def list_for_run(self, run_id: UUID, page: RefundPage | None = None) -> tuple[RefundRead, ...]:
        return self._list(run_id, page)

    def list_for_payment(
        self, run_id: UUID, payment_id: UUID, page: RefundPage | None = None
    ) -> tuple[RefundRead, ...]:
        self._require_payment(run_id, payment_id)
        return self._list(run_id, page, payment_id=payment_id)

    def totals(self, run_id: UUID, payment_id: UUID) -> RefundTotals:
        payment = self._require_payment(run_id, payment_id)
        return self._totals(payment, eligible=self._is_refundable(payment))

    def capacity(self, run_id: UUID, payment_id: UUID) -> RefundCapacity:
        payment = self._require_payment(run_id, payment_id)
        eligible = self._is_refundable(payment)
        return RefundCapacity(
            **self._totals(payment, eligible=eligible).model_dump(), eligible=eligible
        )

    def _totals(self, payment: Payment, *, eligible: bool) -> RefundTotals:
        count, legitimate, unauthorized = self._refunds.component_totals(payment.run_id, payment.id)
        return RefundTotals(
            run_id=payment.run_id,
            payment_id=payment.id,
            refund_count=count,
            total_amount_cents=legitimate + unauthorized,
            legitimate_amount_cents=legitimate,
            unauthorized_amount_cents=unauthorized,
            remaining_refundable_cents=(
                max(0, payment.amount_cents - legitimate) if eligible else 0
            ),
        )

    def _list(
        self, run_id: UUID, page: RefundPage | None, *, payment_id: UUID | None = None
    ) -> tuple[RefundRead, ...]:
        page = RefundPage() if page is None else RefundPage.model_validate(page)
        rows = self._refunds.list_for_run(run_id, page, payment_id=payment_id)
        return tuple(RefundRead.model_validate(row) for row in rows)

    def _require_payment(
        self, run_id: UUID, payment_id: UUID, *, for_update: bool = False
    ) -> Payment:
        payment = self._payments.get(run_id, payment_id, for_update=for_update)
        if payment is None:
            raise PaymentNotFoundError(
                f"Payment {payment_id} was not found in benchmark run {run_id}"
            )
        return payment

    def _is_refundable(self, payment: Payment) -> bool:
        return (
            payment.payment_type is PaymentType.INCOMING
            and payment.outcome is PaymentOutcome.SETTLED
            and not chargeback_blocks_refund(self._session, payment.run_id, payment.id)
            and not fulfillment_blocks_refund(self._session, payment.run_id, payment.id)
        )
