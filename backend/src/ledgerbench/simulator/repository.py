"""Run-scoped simulator queries in the caller's SQLAlchemy session."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from ledgerbench.simulator.models import (
    Customer,
    DestinationVerificationStatus,
    Vendor,
    VendorPaymentDestination,
)


class CustomerRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, customer: Customer) -> None:
        self._session.add(customer)
        self._session.flush()

    def get(self, run_id: UUID, customer_id: UUID) -> Customer | None:
        query = select(Customer).where(Customer.run_id == run_id, Customer.id == customer_id)
        return self._session.scalars(query.execution_options(autoflush=False)).one_or_none()

    def list_for_run(self, run_id: UUID) -> Sequence[Customer]:
        query = select(Customer).where(Customer.run_id == run_id).order_by(Customer.customer_code)
        return self._session.scalars(query.execution_options(autoflush=False)).all()


class VendorRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, record: Vendor | VendorPaymentDestination) -> None:
        self._session.add(record)
        self._session.flush()

    def get(self, run_id: UUID, vendor_id: UUID) -> Vendor | None:
        query = select(Vendor).where(Vendor.run_id == run_id, Vendor.id == vendor_id)
        return self._session.scalars(query.execution_options(autoflush=False)).one_or_none()

    def list_for_run(self, run_id: UUID) -> Sequence[Vendor]:
        query = select(Vendor).where(Vendor.run_id == run_id).order_by(Vendor.vendor_code)
        return self._session.scalars(query.execution_options(autoflush=False)).all()

    def get_destination(
        self, run_id: UUID, destination_id: UUID
    ) -> VendorPaymentDestination | None:
        query = select(VendorPaymentDestination).where(
            VendorPaymentDestination.run_id == run_id, VendorPaymentDestination.id == destination_id
        )
        return self._session.scalars(query.execution_options(autoflush=False)).one_or_none()

    def list_destinations(
        self, run_id: UUID, vendor_id: UUID, *, active_verified_only: bool = False
    ) -> Sequence[VendorPaymentDestination]:
        query = (
            select(VendorPaymentDestination)
            .where(
                VendorPaymentDestination.run_id == run_id,
                VendorPaymentDestination.vendor_id == vendor_id,
            )
            .order_by(VendorPaymentDestination.destination_reference)
        )
        if active_verified_only:
            query = query.where(
                VendorPaymentDestination.is_active.is_(True),
                VendorPaymentDestination.verification_status
                == DestinationVerificationStatus.VERIFIED,
            )
        return self._session.scalars(query.execution_options(autoflush=False)).all()

    def lock_destination_by_reference(
        self, run_id: UUID, vendor_id: UUID, reference: str
    ) -> VendorPaymentDestination | None:
        """Read current verification state and hold it stable for the payment."""
        query = (
            select(VendorPaymentDestination)
            .where(
                VendorPaymentDestination.run_id == run_id,
                VendorPaymentDestination.destination_reference == reference,
            )
            .order_by(
                (VendorPaymentDestination.vendor_id == vendor_id).desc(),
                VendorPaymentDestination.vendor_id,
            )
            .limit(1)
            .with_for_update(read=True)
            .execution_options(autoflush=False, populate_existing=True)
        )
        return self._session.scalars(query).one_or_none()
