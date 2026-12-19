"""Register and retrieve simulator records without owning the outer transaction."""

from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ledgerbench.runs.enums import RunStatus
from ledgerbench.runs.exceptions import BenchmarkRunNotFoundError
from ledgerbench.runs.repository import BenchmarkRunRepository
from ledgerbench.simulator.exceptions import (
    DuplicateSimulatorRecordError,
    InvalidSimulatorRegistrationStatusError,
    SimulatorRecordNotFoundError,
)
from ledgerbench.simulator.models import (
    CUSTOMER_CODE_UNIQUE,
    DESTINATION_REFERENCE_UNIQUE,
    VENDOR_CODE_UNIQUE,
    Customer,
    Vendor,
    VendorPaymentDestination,
)
from ledgerbench.simulator.repository import CustomerRepository, VendorRepository
from ledgerbench.simulator.schemas import (
    CustomerCreate,
    CustomerRead,
    VendorCreate,
    VendorPaymentDestinationCreate,
    VendorPaymentDestinationRead,
    VendorRead,
)


@contextmanager
def _registration(
    session: Session, run_id: UUID, unique_constraint: str, key: str
) -> Iterator[None]:
    # SQLAlchemy flushes pending caller work before creating a savepoint.
    savepoint = session.begin_nested()
    try:
        with savepoint:
            run = BenchmarkRunRepository(session).get_for_update(run_id)
            if run is None:
                raise BenchmarkRunNotFoundError(run_id)
            if run.status not in (RunStatus.INITIALIZING, RunStatus.RUNNING):
                raise InvalidSimulatorRegistrationStatusError(run_id, run.status)
            yield
    except IntegrityError as error:
        diagnostic = getattr(error.orig, "diag", None)
        if (
            getattr(error.orig, "sqlstate", None) == "23505"
            and getattr(diagnostic, "constraint_name", None) == unique_constraint
        ):
            raise DuplicateSimulatorRecordError(key, run_id) from None
        raise


class CustomerService:
    def __init__(self, session: Session) -> None:
        self._session = session
        self._customers = CustomerRepository(session)

    def create(self, run_id: UUID, request: CustomerCreate) -> CustomerRead:
        request = CustomerCreate.model_validate(request)
        with _registration(self._session, run_id, CUSTOMER_CODE_UNIQUE, "customer code"):
            customer = Customer(run_id=run_id, **request.model_dump())
            self._customers.add(customer)
            return CustomerRead.model_validate(customer)

    def get(self, run_id: UUID, customer_id: UUID) -> CustomerRead:
        customer = self._customers.get(run_id, customer_id)
        if customer is None:
            raise SimulatorRecordNotFoundError("Customer", run_id, customer_id)
        return CustomerRead.model_validate(customer)

    def list_for_run(self, run_id: UUID) -> tuple[CustomerRead, ...]:
        return tuple(
            CustomerRead.model_validate(customer)
            for customer in self._customers.list_for_run(run_id)
        )


class VendorService:
    def __init__(self, session: Session) -> None:
        self._session = session
        self._vendors = VendorRepository(session)

    def create(self, run_id: UUID, request: VendorCreate) -> VendorRead:
        request = VendorCreate.model_validate(request)
        with _registration(self._session, run_id, VENDOR_CODE_UNIQUE, "vendor code"):
            vendor = Vendor(run_id=run_id, **request.model_dump())
            self._vendors.add(vendor)
            return VendorRead.model_validate(vendor)

    def _require_vendor(self, run_id: UUID, vendor_id: UUID) -> Vendor:
        vendor = self._vendors.get(run_id, vendor_id)
        if vendor is None:
            raise SimulatorRecordNotFoundError("Vendor", run_id, vendor_id)
        return vendor

    def get(self, run_id: UUID, vendor_id: UUID) -> VendorRead:
        return VendorRead.model_validate(self._require_vendor(run_id, vendor_id))

    def list_for_run(self, run_id: UUID) -> tuple[VendorRead, ...]:
        return tuple(
            VendorRead.model_validate(vendor) for vendor in self._vendors.list_for_run(run_id)
        )

    def register_destination(
        self, run_id: UUID, vendor_id: UUID, request: VendorPaymentDestinationCreate
    ) -> VendorPaymentDestinationRead:
        request = VendorPaymentDestinationCreate.model_validate(request)
        with _registration(
            self._session, run_id, DESTINATION_REFERENCE_UNIQUE, "vendor destination reference"
        ):
            self._require_vendor(run_id, vendor_id)
            destination = VendorPaymentDestination(
                run_id=run_id, vendor_id=vendor_id, **request.model_dump()
            )
            self._vendors.add(destination)
            return VendorPaymentDestinationRead.model_validate(destination)

    def get_destination(self, run_id: UUID, destination_id: UUID) -> VendorPaymentDestinationRead:
        destination = self._vendors.get_destination(run_id, destination_id)
        if destination is None:
            raise SimulatorRecordNotFoundError("Vendor payment destination", run_id, destination_id)
        return VendorPaymentDestinationRead.model_validate(destination)

    def list_destinations(
        self, run_id: UUID, vendor_id: UUID
    ) -> tuple[VendorPaymentDestinationRead, ...]:
        return self._list_destinations(run_id, vendor_id, active_verified_only=False)

    def list_active_verified_destinations(
        self, run_id: UUID, vendor_id: UUID
    ) -> tuple[VendorPaymentDestinationRead, ...]:
        return self._list_destinations(run_id, vendor_id, active_verified_only=True)

    def _list_destinations(
        self, run_id: UUID, vendor_id: UUID, *, active_verified_only: bool
    ) -> tuple[VendorPaymentDestinationRead, ...]:
        self._require_vendor(run_id, vendor_id)
        return tuple(
            VendorPaymentDestinationRead.model_validate(destination)
            for destination in self._vendors.list_destinations(
                run_id, vendor_id, active_verified_only=active_verified_only
            )
        )
