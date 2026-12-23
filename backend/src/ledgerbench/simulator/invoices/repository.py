"""Invoice persistence in the caller's session."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import Select, and_, func, select
from sqlalchemy.orm import Session

from ledgerbench.simulator.invoices.models import Invoice
from ledgerbench.simulator.invoices.schemas import InvoiceQuery, InvoiceSettlement
from ledgerbench.simulator.payments.models import Payment, PaymentOutcome


class InvoiceRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, invoice: Invoice) -> None:
        self._session.add(invoice)

    def flush(self) -> None:
        self._session.flush()

    def get(self, run_id: UUID, invoice_id: UUID, *, for_update: bool = False) -> Invoice | None:
        query = self._for_run(run_id).where(Invoice.id == invoice_id)
        if for_update:
            query = query.with_for_update().execution_options(populate_existing=True)
        return self._session.scalars(query).one_or_none()

    def get_by_number(self, run_id: UUID, invoice_number: str) -> Invoice | None:
        query = self._for_run(run_id).where(Invoice.invoice_number == invoice_number)
        return self._session.scalars(query).one_or_none()

    def get_settlement(self, run_id: UUID, invoice_id: UUID) -> InvoiceSettlement | None:
        query = (
            select(
                Invoice.amount_cents,
                Invoice.status,
                Invoice.currency,
                func.coalesce(
                    func.sum(Payment.amount_cents).filter(
                        Payment.outcome == PaymentOutcome.SETTLED
                    ),
                    0,
                ),
                func.coalesce(
                    func.sum(Payment.amount_cents).filter(
                        Payment.outcome == PaymentOutcome.MISDIRECTED
                    ),
                    0,
                ),
            )
            .outerjoin(
                Payment, and_(Payment.run_id == Invoice.run_id, Payment.invoice_id == Invoice.id)
            )
            .where(Invoice.run_id == run_id, Invoice.id == invoice_id)
            .group_by(Invoice.id)
            .execution_options(autoflush=False)
        )
        row = self._session.execute(query).one_or_none()
        if row is None:
            return None
        amount, status, currency, settled, misdirected = row
        return InvoiceSettlement(
            run_id=run_id,
            invoice_id=invoice_id,
            invoice_amount_cents=amount,
            status=status,
            currency=currency,
            settled_amount_cents=int(settled),
            outstanding_amount_cents=amount - int(settled),
            misdirected_amount_cents=int(misdirected),
        )

    def list_for_run(self, run_id: UUID, filters: InvoiceQuery) -> Sequence[Invoice]:
        query = self._for_run(run_id)
        for column, value in (
            (Invoice.customer_id, filters.customer_id),
            (Invoice.vendor_id, filters.vendor_id),
            (Invoice.invoice_type, filters.invoice_type),
            (Invoice.status, filters.status),
        ):
            if value is not None:
                query = query.where(column == value)
        query = query.order_by(Invoice.invoice_number).limit(filters.limit).offset(filters.offset)
        return self._session.scalars(query).all()

    @staticmethod
    def _for_run(run_id: UUID) -> Select[tuple[Invoice]]:
        return select(Invoice).where(Invoice.run_id == run_id).execution_options(autoflush=False)
