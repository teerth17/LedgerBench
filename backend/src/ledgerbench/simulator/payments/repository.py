"""Run-scoped payment and destination lookups."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from ledgerbench.simulator.models import DestinationVerificationStatus, VendorPaymentDestination
from ledgerbench.simulator.payments.models import Payment
from ledgerbench.simulator.payments.schemas import PaymentPage


class PaymentRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, payment: Payment) -> None:
        self._session.add(payment)
        self._session.flush()

    def get(self, run_id: UUID, payment_id: UUID, *, for_update: bool = False) -> Payment | None:
        query = select(Payment).where(Payment.run_id == run_id, Payment.id == payment_id)
        if for_update:
            query = query.with_for_update().execution_options(populate_existing=True)
        return self._session.scalars(query.execution_options(autoflush=False)).one_or_none()

    def list_for_run(
        self, run_id: UUID, page: PaymentPage, *, invoice_id: UUID | None = None
    ) -> Sequence[Payment]:
        query = select(Payment).where(Payment.run_id == run_id)
        if invoice_id is not None:
            query = query.where(Payment.invoice_id == invoice_id)
        query = query.order_by(Payment.created_at, Payment.id).limit(page.limit).offset(page.offset)
        return self._session.scalars(query.execution_options(autoflush=False)).all()

    def verified_destination(self, run_id: UUID, vendor_id: UUID, reference: str) -> bool:
        destination = VendorPaymentDestination
        query = (
            select(destination.is_active, destination.verification_status)
            .where(
                destination.run_id == run_id,
                destination.vendor_id == vendor_id,
                destination.destination_reference == reference,
            )
            .with_for_update(read=True)
        )
        result = self._session.execute(query).one_or_none()
        return (
            result is not None
            and result.is_active
            and (result.verification_status is DestinationVerificationStatus.VERIFIED)
        )
