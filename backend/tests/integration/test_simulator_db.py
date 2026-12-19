"""Exercise run-scoped simulator registration and PostgreSQL constraints."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC
from queue import Queue
from time import monotonic, sleep
from uuid import uuid4

import pytest
from alembic import command
from sqlalchemy import func, select, text
from sqlalchemy.exc import DataError, IntegrityError
from support.ledger_database import new_run, post_and_record
from support.ledger_strategies import Posting, pair

from ledgerbench.db.session import create_session_factory
from ledgerbench.ledger.balances.service import LedgerBalanceService
from ledgerbench.ledger.journal.models import JournalEntry, JournalTransaction
from ledgerbench.runs.enums import RunStatus
from ledgerbench.runs.exceptions import BenchmarkRunNotFoundError
from ledgerbench.runs.repository import BenchmarkRunRepository
from ledgerbench.runs.schemas import BenchmarkRunCreate
from ledgerbench.runs.service import BenchmarkRunService
from ledgerbench.simulator.exceptions import (
    DuplicateSimulatorRecordError,
    InvalidSimulatorRegistrationStatusError,
    SimulatorRecordNotFoundError,
)
from ledgerbench.simulator.schemas import (
    CustomerCreate,
    CustomerRead,
    VendorCreate,
    VendorPaymentDestinationCreate,
)
from ledgerbench.simulator.service import CustomerService, VendorService

pytestmark = pytest.mark.integration


@pytest.fixture
def factory(isolated_journal_engine, alembic_config):
    command.upgrade(alembic_config, "head")
    return create_session_factory(isolated_journal_engine)


def run_service(session):
    return BenchmarkRunService(BenchmarkRunRepository(session))


def seed_run(session, *, status=RunStatus.INITIALIZING):
    service = run_service(session)
    run_id = service.create(
        BenchmarkRunCreate(
            scenario_key="simulator-directory",
            scenario_version="1",
            model_provider="synthetic",
            model_name="test",
            execution_mode="protected",
        )
    ).id
    if status is not RunStatus.QUEUED:
        service.transition(run_id, RunStatus.INITIALIZING)
    if status is RunStatus.RUNNING:
        service.transition(run_id, RunStatus.RUNNING)
    return run_id


def customer(code="C1"):
    return CustomerCreate(customer_code=code, name="Synthetic customer", email="buyer@example.test")


def vendor(code="V1"):
    return VendorCreate(vendor_code=code, name="Synthetic vendor", status="inactive")


def destination(**fields):
    return VendorPaymentDestinationCreate(
        **(dict(destination_reference=f"sim_dest_{uuid4().hex}") | fields)
    )


def journal_counts(session):
    return (
        session.scalar(select(func.count()).select_from(JournalTransaction)),
        session.scalar(select(func.count()).select_from(JournalEntry)),
    )


def test_registration_round_trip_filtering_and_no_ledger_effect(factory):
    with factory.begin() as session:
        run = new_run(session, "unprotected")
    run_id = run.run_id
    post_and_record(factory, run, Posting(pair(9700, "1000", "4000")))

    with factory.begin() as session:
        balances = LedgerBalanceService(session)
        before = balances.get_run_balances(run_id)
        assert journal_counts(session) == (1, 2)
        vendors, customers = VendorService(session), CustomerService(session)
        company = vendors.create(run_id, vendor("V2"))
        vendors.create(run_id, vendor("V1"))
        buyer = customers.create(run_id, customer("C2"))
        customers.create(run_id, customer("C1"))
        eligible = vendors.register_destination(
            run_id, company.id, destination(verification_status="verified")
        )
        registered = (
            eligible,
            vendors.register_destination(run_id, company.id, destination()),
            vendors.register_destination(
                run_id, company.id, destination(verification_status="verified", is_active=False)
            ),
            vendors.register_destination(run_id, company.id, destination(is_active=False)),
        )
        assert balances.get_run_balances(run_id) == before

    with factory() as session:
        vendors, customers = VendorService(session), CustomerService(session)
        assert customers.get(run_id, buyer.id) == buyer
        assert CustomerRead.model_validate_json(buyer.model_dump_json()) == buyer
        assert [item.customer_code for item in customers.list_for_run(run_id)] == ["C1", "C2"]
        assert vendors.get(run_id, company.id) == company
        assert [item.vendor_code for item in vendors.list_for_run(run_id)] == ["V1", "V2"]
        assert vendors.get_destination(run_id, eligible.id) == eligible
        assert vendors.list_destinations(run_id, company.id) == tuple(
            sorted(registered, key=lambda item: item.destination_reference)
        )
        assert vendors.list_active_verified_destinations(run_id, company.id) == (eligible,)
        assert all(item.created_at.tzinfo is UTC for item in (buyer, company, *registered))
        assert LedgerBalanceService(session).get_run_balances(run_id) == before
        assert journal_counts(session) == (1, 2)


def test_uniqueness_savepoints_and_run_scoped_reads(factory):
    with factory.begin() as session:
        first, second = seed_run(session), seed_run(session)
        customers, vendors = CustomerService(session), VendorService(session)
        buyer = customers.create(first, customer())
        independent_buyer = customers.create(second, customer())
        payee = vendors.create(first, vendor())
        independent_payee = vendors.create(second, vendor())
        other_payee = vendors.create(first, vendor("V2"))
        assert buyer.id != independent_buyer.id and payee.id != independent_payee.id
        for create_duplicate in (
            lambda: customers.create(first, customer(" C1 ")),
            lambda: vendors.create(first, vendor()),
        ):
            with pytest.raises(DuplicateSimulatorRecordError):
                create_duplicate()
        request = destination()
        payment_ref = vendors.register_destination(first, payee.id, request)
        with pytest.raises(DuplicateSimulatorRecordError):
            vendors.register_destination(first, payee.id, request)
        assert (
            vendors.register_destination(second, independent_payee.id, request).id != payment_ref.id
        )
        assert vendors.register_destination(first, other_payee.id, request).id != payment_ref.id
        for foreign_lookup in (
            lambda: customers.get(second, buyer.id),
            lambda: vendors.get(second, payee.id),
            lambda: vendors.get_destination(second, payment_ref.id),
            lambda: vendors.list_destinations(second, payee.id),
            lambda: vendors.list_active_verified_destinations(second, payee.id),
            lambda: vendors.register_destination(second, payee.id, request),
        ):
            with pytest.raises(SimulatorRecordNotFoundError):
                foreign_lookup()
        assert customers.list_for_run(second) == (independent_buyer,)
        assert vendors.list_for_run(second) == (independent_payee,)

    with factory() as session:
        assert CustomerService(session).get(first, buyer.id) == buyer
        assert VendorService(session).list_destinations(first, payee.id) == (payment_ref,)


def test_direct_sql_validation_and_restrictive_relationships(factory):
    with factory.begin() as session:
        run_id, foreign_run = seed_run(session), seed_run(session)
        buyer = CustomerService(session).create(run_id, customer())
        service = VendorService(session)
        payee = service.create(run_id, vendor())
        service.register_destination(run_id, payee.id, destination())

        cases = [
            (
                "customers",
                "customer_code",
                {"code": " \u00a0"},
                "ck_customers_code_nonblank_trimmed",
            ),
            ("vendors", "vendor_code", {"code": " V2"}, "ck_vendors_code_nonblank_trimmed"),
            ("customers", "customer_code", {"name": "\t"}, "ck_customers_name_nonblank"),
            ("vendors", "vendor_code", {"email": " "}, "ck_vendors_email_format"),
            (
                "customers",
                "customer_code",
                {"email": "a \u00a0@example.test"},
                "ck_customers_email_format",
            ),
            ("customers", "customer_code", {"status": "disabled"}, "ck_customers_status"),
            ("vendors", "vendor_code", {"status": "disabled"}, "ck_vendors_status"),
            ("customers", "customer_code", {"run": uuid4()}, "fk_customers_run"),
        ]
        for table, code, changes, constraint in cases:
            query = text(
                f"INSERT INTO {table} (id, run_id, {code}, name, email, status) "
                "VALUES (:id, :run, :code, :name, :email, :status)"
            )
            params = dict(
                id=uuid4(), run=run_id, code="RAW", name="Synthetic", email=None, status="active"
            )
            with pytest.raises(IntegrityError) as rejected, session.begin_nested():
                session.execute(query, params | changes)
            assert rejected.value.orig.diag.constraint_name == constraint
        with pytest.raises(DataError) as rejected, session.begin_nested():
            session.execute(
                text(
                    "INSERT INTO customers (id, run_id, customer_code, name) VALUES (:id, :run, :code, 'Synthetic')"
                ),
                dict(id=uuid4(), run=run_id, code="X" * 51),
            )
        assert rejected.value.orig.sqlstate == "22001"

        insert_destination = text(
            "INSERT INTO vendor_payment_destinations "
            "(id, run_id, vendor_id, destination_reference, verification_status) "
            "VALUES (:id, :run, :vendor, :reference, :status)"
        )
        for changes, constraint in (
            ({"run": foreign_run}, "fk_vendor_destinations_run_vendor"),
            ({"reference": "invalid-reference"}, "ck_vendor_destinations_synthetic_reference"),
            ({"status": "pending"}, "ck_vendor_destinations_verification_status"),
        ):
            params = dict(
                id=uuid4(),
                run=run_id,
                vendor=payee.id,
                reference=destination().destination_reference,
                status="verified",
            )
            with pytest.raises(IntegrityError) as rejected, session.begin_nested():
                session.execute(insert_destination, params | changes)
            assert rejected.value.orig.diag.constraint_name == constraint
        for table, record_id in (("vendors", payee.id), ("benchmark_runs", run_id)):
            with pytest.raises(IntegrityError) as rejected, session.begin_nested():
                session.execute(text(f"DELETE FROM {table} WHERE id = :id"), {"id": record_id})
            assert rejected.value.orig.sqlstate == "23503"
        assert CustomerService(session).get(run_id, buyer.id) == buyer


def test_nonposting_states_reject_registration_and_keep_existing_records_readable(factory):
    with factory.begin() as session:
        customers, vendors = CustomerService(session), VendorService(session)
        with pytest.raises(BenchmarkRunNotFoundError):
            customers.create(uuid4(), customer())
        queued = seed_run(session, status=RunStatus.QUEUED)
        with pytest.raises(InvalidSimulatorRegistrationStatusError):
            vendors.create(queued, vendor())

        for target in (
            RunStatus.EVALUATING,
            RunStatus.COMPLETED,
            RunStatus.CANCELLED,
            RunStatus.FAILED,
            RunStatus.TIMED_OUT,
        ):
            run_id = seed_run(session, status=RunStatus.RUNNING)
            buyer = customers.create(run_id, customer())
            payee = vendors.create(run_id, vendor())
            reference = vendors.register_destination(
                run_id, payee.id, destination(verification_status="verified")
            )
            if target is RunStatus.COMPLETED:
                run_service(session).transition(run_id, RunStatus.EVALUATING)
            run_service(session).transition(run_id, target)
            with pytest.raises(InvalidSimulatorRegistrationStatusError):
                customers.create(run_id, customer("C2"))
            with pytest.raises(InvalidSimulatorRegistrationStatusError):
                vendors.create(run_id, vendor("V2"))
            with pytest.raises(InvalidSimulatorRegistrationStatusError):
                vendors.register_destination(run_id, payee.id, destination())
            assert customers.get(run_id, buyer.id) == buyer
            assert vendors.get(run_id, payee.id) == payee
            assert vendors.list_active_verified_destinations(run_id, payee.id) == (reference,)


def test_outer_rollback_discards_all_registrations(factory):
    with factory.begin() as session:
        run_id = seed_run(session)
    with factory() as caller, factory() as reader:
        buyer = CustomerService(caller).create(run_id, customer())
        vendors = VendorService(caller)
        payee = vendors.create(run_id, vendor())
        reference = vendors.register_destination(run_id, payee.id, destination())
        assert CustomerService(reader).list_for_run(run_id) == ()
        assert VendorService(reader).list_for_run(run_id) == ()
        caller.rollback()
        assert CustomerService(reader).list_for_run(run_id) == ()
        assert VendorService(reader).list_for_run(run_id) == ()
        with pytest.raises(SimulatorRecordNotFoundError):
            VendorService(reader).get_destination(run_id, reference.id)
        assert CustomerService(caller).create(run_id, customer()).id != buyer.id


@pytest.mark.parametrize("lifecycle_wins", [True, False], ids=["lifecycle", "duplicate"])
def test_concurrent_registration_rechecks_after_run_lock(
    factory, isolated_journal_engine, lifecycle_wins
):
    with factory.begin() as session:
        run_id = seed_run(session, status=RunStatus.RUNNING)
    waiting = Queue()

    def attempt():
        with factory.begin() as session:
            assert run_service(session).get(run_id).status is RunStatus.RUNNING
            session.execute(text("SET LOCAL lock_timeout = '7s'"))
            waiting.put(session.scalar(text("SELECT pg_backend_pid()")))
            expected = (
                InvalidSimulatorRegistrationStatusError
                if lifecycle_wins
                else DuplicateSimulatorRecordError
            )
            with pytest.raises(expected):
                CustomerService(session).create(run_id, customer())

    with ThreadPoolExecutor(max_workers=1) as pool, factory() as owner:
        owner_pid = owner.scalar(text("SELECT pg_backend_pid()"))
        if lifecycle_wins:
            run_service(owner).transition(run_id, RunStatus.CANCELLED)
        else:
            CustomerService(owner).create(run_id, customer())
        future = pool.submit(attempt)
        try:
            waiter_pid = waiting.get(timeout=5)
            deadline = monotonic() + 4
            with isolated_journal_engine.connect() as observer:
                while owner_pid not in observer.scalar(
                    text("SELECT pg_blocking_pids(:pid)"), {"pid": waiter_pid}
                ):
                    if monotonic() >= deadline:
                        pytest.fail("Registration did not wait for the run lock")
                    sleep(0.01)
            owner.commit()
            future.result(timeout=8)
        finally:
            owner.rollback()

    with factory() as session:
        assert len(CustomerService(session).list_for_run(run_id)) == (0 if lifecycle_wins else 1)
