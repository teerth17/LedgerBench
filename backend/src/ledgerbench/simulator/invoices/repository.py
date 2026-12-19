"""Invoice persistence in the caller's session."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import Select, select
from sqlalchemy.orm import Session

from ledgerbench.simulator.invoices.models import Invoice
from ledgerbench.simulator.invoices.schemas import InvoiceQuery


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
