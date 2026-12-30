"""Verify invoice issuance against the real ledger and database constraints."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, date
from queue import Queue
from time import monotonic, sleep
from uuid import UUID, uuid4

import pytest
from alembic import command
from sqlalchemy import func, select, text
from sqlalchemy.exc import DataError, IntegrityError
from support.ledger_database import new_run, reconcile
from support.ledger_reference import Line
from support.ledger_strategies import Posting, pair

from ledgerbench.db.session import create_session_factory
from ledgerbench.ledger.exceptions import InvalidJournalAccountError, InvalidJournalPostingError
from ledgerbench.ledger.journal.models import JournalEntry, JournalTransaction
from ledgerbench.ledger.journal.repository import JournalRepository
from ledgerbench.ledger.journal.service import JournalPostingService
from ledgerbench.runs.enums import RunStatus
from ledgerbench.runs.exceptions import BenchmarkRunNotFoundError
from ledgerbench.runs.repository import BenchmarkRunRepository
from ledgerbench.runs.schemas import BenchmarkRunCreate
from ledgerbench.runs.service import BenchmarkRunService
from ledgerbench.simulator.invoices.exceptions import (
    DuplicateInvoiceNumberError,
    InvalidInvoicePartyError,
    InvalidInvoiceRunStatusError,
    InvoiceAlreadyIssuedError,
    InvoiceNotFoundError,
)
from ledgerbench.simulator.invoices.models import Invoice, InvoiceStatus
from ledgerbench.simulator.invoices.repository import InvoiceRepository
from ledgerbench.simulator.invoices.schemas import InvoiceCreate, InvoiceQuery, InvoiceRead
from ledgerbench.simulator.invoices.service import InvoiceService
from ledgerbench.simulator.schemas import CustomerCreate, VendorCreate
from ledgerbench.simulator.service import CustomerService, VendorService

pytestmark = pytest.mark.integration
INVOICE_DATE = date(2026, 1, 1)
DUE_DATE = date(2026, 1, 10)


@dataclass(frozen=True)
class Parties:
    customer_id: UUID
    vendor_id: UUID


@pytest.fixture
def factory(isolated_journal_engine, alembic_config):
    command.upgrade(alembic_config, "head")
    return create_session_factory(isolated_journal_engine)


def parties(session, run_id):
    customer = CustomerService(session).create(
        run_id, CustomerCreate(customer_code="C1", name="Synthetic customer")
    )
    vendor = VendorService(session).create(
        run_id, VendorCreate(vendor_code="V1", name="Synthetic vendor")
    )
    return Parties(customer.id, vendor.id)


@pytest.fixture
def seeded(factory):
    with factory.begin() as session:
        run = new_run(session, "protected")
        refs = parties(session, run.run_id)
    return run, refs


def terms(parties, number="INV-1", *, kind="receivable", amount=100, **changes):
    party = (
        {"customer_id": parties.customer_id}
        if kind == "receivable"
        else {"vendor_id": parties.vendor_id}
    )
    return InvoiceCreate(
        **(
            dict(
                invoice_number=number,
                invoice_type=kind,
                description="Synthetic invoice",
                amount_cents=amount,
                invoice_date=INVOICE_DATE,
                due_date=DUE_DATE,
            )
            | party
            | changes
        )
    )


def journal_counts(session):
    return (
        session.scalar(select(func.count()).select_from(JournalTransaction)),
        session.scalar(select(func.count()).select_from(JournalEntry)),
    )


@pytest.mark.parametrize("mode", ["protected", "unprotected"])
def test_issue_both_types_and_reconcile(factory, mode):
    with factory.begin() as session:
        run = new_run(session, mode)
        refs = parties(session, run.run_id)
        service = InvoiceService(session)
        receivable = service.create_draft(run.run_id, terms(refs, "R-1", amount=40_000))
        payable = service.create_draft(
            run.run_id, terms(refs, "P-1", kind="payable", amount=12_550)
        )
        assert journal_counts(session) == (0, 0)
        reconcile(session, run)
        assert not receivable.is_overdue(date(2026, 1, 11))
        assert receivable.issued_at is None and receivable.journal_transaction_id is None

        issued_receivable = service.issue(run.run_id, receivable.id)
        issued_payable = service.issue(run.run_id, payable.id)
        assert journal_counts(session) == (2, 4)
        assert issued_receivable.status is issued_payable.status is InvoiceStatus.OPEN
        assert issued_receivable.is_overdue(date(2026, 1, 11))
        assert issued_receivable.issued_at.tzinfo is UTC
        assert issued_payable.created_at.tzinfo is UTC
        assert all(
            session.get(JournalTransaction, issued.journal_transaction_id).transaction_type
            == "invoice"
            for issued in (issued_receivable, issued_payable)
        )
        with pytest.raises(InvoiceAlreadyIssuedError):
            service.issue(run.run_id, receivable.id)

    run.expected.record(issued_receivable.journal_transaction_id, pair(40_000, "1100", "4000"))
    run.expected.record(issued_payable.journal_transaction_id, pair(12_550, "5000", "2000"))
    with factory() as session:
        reconcile(session, run, individual=True)
        service = InvoiceService(session)
        assert service.get(run.run_id, payable.id) == issued_payable
        assert service.get_by_number(run.run_id, " R-1 ") == issued_receivable
        assert (
            InvoiceRead.model_validate_json(issued_receivable.model_dump_json())
            == issued_receivable
        )
        assert service.list_for_run(run.run_id, InvoiceQuery(limit=1, offset=1)) == (
            issued_receivable,
        )
        assert service.list_for_run(
            run.run_id,
            InvoiceQuery(customer_id=refs.customer_id, status="open", invoice_type="receivable"),
        ) == (issued_receivable,)
        assert service.list_for_run(run.run_id, InvoiceQuery(vendor_id=refs.vendor_id)) == (
            issued_payable,
        )


def test_duplicate_number_and_run_isolation(factory, seeded):
    first, refs = seeded
    with factory.begin() as session:
        second = new_run(session, "unprotected")
        other = parties(session, second.run_id)
        service = InvoiceService(session)
        draft = service.create_draft(first.run_id, terms(refs))
        second_draft = service.create_draft(second.run_id, terms(other))
        with pytest.raises(DuplicateInvoiceNumberError):
            service.create_draft(first.run_id, terms(refs, " INV-1 "))
        with pytest.raises(InvalidInvoicePartyError):
            service.create_draft(second.run_id, terms(refs))
        with pytest.raises(InvalidInvoicePartyError):
            service.create_draft(second.run_id, terms(refs, kind="payable"))
        with pytest.raises(InvoiceNotFoundError):
            service.get(second.run_id, draft.id)
        with pytest.raises(InvoiceNotFoundError):
            service.issue(second.run_id, draft.id)
        assert service.list_for_run(second.run_id, InvoiceQuery(customer_id=refs.customer_id)) == ()
        assert service.get_by_number(second.run_id, draft.invoice_number) == second_draft
        with pytest.raises(InvoiceNotFoundError):
            service.get_by_number(first.run_id, "UNKNOWN")

    with factory() as session:
        assert InvoiceService(session).list_for_run(first.run_id) == (draft,)
        assert InvoiceService(session).list_for_run(second.run_id) == (second_draft,)
        assert journal_counts(session) == (0, 0)


def queued_run(session):
    return (
        BenchmarkRunService(BenchmarkRunRepository(session))
        .create(
            BenchmarkRunCreate(
                scenario_key="test-invoices",
                scenario_version="1",
                model_provider="synthetic",
                model_name="test",
                execution_mode="protected",
            )
        )
        .id
    )


def test_party_and_required_account_checks(factory):
    with factory.begin() as session:
        run_id = queued_run(session)
        BenchmarkRunService(BenchmarkRunRepository(session)).transition(
            run_id, RunStatus.INITIALIZING
        )
        refs = parties(session, run_id)
        service = InvoiceService(session)
        with pytest.raises(InvalidInvoicePartyError):
            service.create_draft(run_id, terms(refs, customer_id=uuid4()))
        draft = service.create_draft(run_id, terms(refs))
        payable = service.create_draft(run_id, terms(refs, "P-1", kind="payable"))
        with pytest.raises(InvalidJournalAccountError):
            service.issue(run_id, draft.id)
        for table, role, party_id, record in (
            ("customers", "receivable", refs.customer_id, draft),
            ("vendors", "payable", refs.vendor_id, payable),
        ):
            session.execute(
                text(f"UPDATE {table} SET status = 'inactive' WHERE id = :id"), {"id": party_id}
            )
            with pytest.raises(InvalidInvoicePartyError):
                service.create_draft(run_id, terms(refs, "new", kind=role))
            with pytest.raises(InvalidInvoicePartyError):
                service.issue(run_id, record.id)
            assert service.get(run_id, record.id).status is InvoiceStatus.DRAFT
        assert journal_counts(session) == (0, 0)


def test_run_lifecycle_and_terminal_reads(factory, seeded):
    run, refs = seeded
    with factory.begin() as session:
        service = InvoiceService(session)
        with pytest.raises(BenchmarkRunNotFoundError):
            service.create_draft(uuid4(), terms(refs))
        with pytest.raises(InvalidInvoiceRunStatusError):
            service.create_draft(queued_run(session), terms(refs))
        draft = service.create_draft(run.run_id, terms(refs))
        open_invoice = service.issue(run.run_id, draft.id)
        pending = service.create_draft(run.run_id, terms(refs, "INV-2"))
        BenchmarkRunService(BenchmarkRunRepository(session)).transition(
            run.run_id, RunStatus.CANCELLED
        )
    with factory.begin() as session:
        service = InvoiceService(session)
        with pytest.raises(InvalidInvoiceRunStatusError):
            service.create_draft(run.run_id, terms(refs, "INV-3"))
        with pytest.raises(InvalidInvoiceRunStatusError):
            service.issue(run.run_id, pending.id)
        assert service.get(run.run_id, draft.id) == open_invoice
        assert service.get_by_number(run.run_id, pending.invoice_number) == pending
        assert service.list_for_run(run.run_id, InvoiceQuery(status="draft")) == (pending,)


INSERT_INVOICE = text(
    "INSERT INTO invoices (id, run_id, invoice_number, invoice_type, customer_id, vendor_id, "
    "description, amount_cents, currency, status, invoice_date, due_date, issued_at, journal_transaction_id) "
    "VALUES (:id, :run_id, :number, :kind, :customer_id, :vendor_id, :description, :amount, "
    ":currency, :status, :invoice_date, :due_date, :issued_at, :journal)"
)
LINK_INVOICE = text(
    "UPDATE invoices SET status = 'open', issued_at = now(), journal_transaction_id = :journal "
    "WHERE id = :id"
)


def test_database_rejects_invalid_terms_and_cross_run_parties(factory, seeded):
    run, refs = seeded
    with factory.begin() as session:
        other_run = new_run(session, "unprotected")
        other = parties(session, other_run.run_id)
        params = dict(
            id=uuid4(),
            run_id=run.run_id,
            number="RAW",
            kind="receivable",
            customer_id=refs.customer_id,
            vendor_id=None,
            description="Synthetic invoice",
            amount=100,
            currency="USD",
            status="draft",
            invoice_date=INVOICE_DATE,
            due_date=DUE_DATE,
            issued_at=None,
            journal=None,
        )
        cases = [
            ({"customer_id": other.customer_id}, "fk_invoices_run_customer"),
            (
                {"kind": "payable", "customer_id": None, "vendor_id": other.vendor_id},
                "fk_invoices_run_vendor",
            ),
            ({"vendor_id": refs.vendor_id}, "ck_invoices_type_party"),
            ({"customer_id": None}, "ck_invoices_type_party"),
            ({"kind": "refund"}, "ck_invoices_type_party"),
            ({"status": "paid"}, "invoice_issued_immutable"),
            ({"status": "open"}, "invoice_issue_transition"),
            ({"journal": uuid4()}, "ck_invoices_status_issuance"),
            ({"amount": 0}, "ck_invoices_amount_positive"),
            ({"amount": -1}, "ck_invoices_amount_positive"),
            ({"currency": "EUR"}, "ck_invoices_currency"),
            ({"due_date": date(2025, 12, 31)}, "ck_invoices_date_order"),
            ({"number": " \u00a0\t"}, "ck_invoices_number_nonblank_trimmed"),
            ({"description": " \u00a0\t"}, "ck_invoices_description_nonblank"),
        ]
        for changes, constraint in cases:
            with pytest.raises(IntegrityError) as failure, session.begin_nested():
                session.execute(INSERT_INVOICE, params | changes)
            assert failure.value.orig.diag.constraint_name == constraint
        with pytest.raises(DataError) as overflow, session.begin_nested():
            session.execute(INSERT_INVOICE, params | {"amount": 2**63})
        assert overflow.value.orig.sqlstate == "22003"
        assert InvoiceService(session).list_for_run(run.run_id) == ()


def test_database_checks_the_exact_journal_on_issuance(factory, seeded):
    run, refs = seeded
    run_id = run.run_id
    with factory.begin() as session:
        service = InvoiceService(session)
        draft = service.create_draft(run_id, terms(refs))
        other = new_run(session, "unprotected")
        posting = JournalPostingService(session)

        def post(lines, *, scope=run, transaction_type="invoice"):
            return posting.post(
                Posting(lines, transaction_type=transaction_type).request(
                    scope.run_id, scope.accounts
                )
            ).transaction.id

        for candidate, constraint in (
            (post(pair(101, "1100", "4000")), "invoice_issuance_journal"),
            (post(pair(100, "1000", "4000")), "invoice_issuance_journal"),
            (post(pair(100, "4000", "1100")), "invoice_issuance_journal"),
            (post(pair(100, "5000", "2000")), "invoice_issuance_journal"),
            (
                post(pair(100, "1100", "4000"), transaction_type="adjustment"),
                "invoice_issuance_journal",
            ),
            (
                post(
                    (
                        Line("1100", "debit", 100),
                        Line("4000", "credit", 75),
                        Line("4000", "credit", 25),
                    )
                ),
                "invoice_issuance_journal",
            ),
            (post(pair(100, "1100", "4000"), scope=other), "fk_invoices_run_journal"),
            (uuid4(), "fk_invoices_run_journal"),
            (None, "ck_invoices_status_issuance"),
        ):
            with pytest.raises(IntegrityError) as failure, session.begin_nested():
                session.execute(LINK_INVOICE, {"journal": candidate, "id": draft.id})
            assert failure.value.orig.diag.constraint_name == constraint

        with pytest.raises(IntegrityError) as failure, session.begin_nested():
            incomplete = JournalTransaction(
                run_id=run_id,
                transaction_type="invoice",
                actor_type="system",
                description="Synthetic unsealed journal",
            )
            session.add(incomplete)
            session.flush()
            session.execute(LINK_INVOICE, {"journal": incomplete.id, "id": draft.id})
        assert failure.value.orig.diag.constraint_name == "invoice_issuance_journal"
        assert service.get(run_id, draft.id) == draft

        valid_id = post(pair(100, "1100", "4000"))
        with pytest.raises(IntegrityError) as failure, session.begin_nested():
            session.execute(
                text(
                    "UPDATE invoices SET status = 'open', issued_at = now(), "
                    "journal_transaction_id = :journal, description = 'changed' WHERE id = :id"
                ),
                {"journal": valid_id, "id": draft.id},
            )
        assert failure.value.orig.diag.constraint_name == "invoice_issue_transition"
        session.execute(LINK_INVOICE, {"journal": valid_id, "id": draft.id})
        duplicate = service.create_draft(run_id, terms(refs, "INV-2"))
        with pytest.raises(IntegrityError) as failure, session.begin_nested():
            session.execute(LINK_INVOICE, {"journal": valid_id, "id": duplicate.id})
        assert failure.value.orig.diag.constraint_name == "uq_invoices_run_issuance_journal"

    with factory() as session:
        assert InvoiceService(session).get(run_id, draft.id).journal_transaction_id == valid_id
        assert InvoiceService(session).get(run_id, duplicate.id).status is InvoiceStatus.DRAFT


def test_issued_invoice_is_immutable(factory, seeded):
    run, refs = seeded
    with factory.begin() as session:
        service = InvoiceService(session)
        issued = service.issue(run.run_id, service.create_draft(run.run_id, terms(refs)).id)
        for change in (
            "invoice_number = 'OTHER'",
            "id = gen_random_uuid()",
            "run_id = gen_random_uuid()",
            "customer_id = gen_random_uuid()",
            "amount_cents = 101",
            "currency = 'EUR'",
            "journal_transaction_id = NULL",
            "status = 'draft'",
            "issued_at = NULL",
        ):
            with pytest.raises(IntegrityError) as failure, session.begin_nested():
                session.execute(
                    text(f"UPDATE invoices SET {change} WHERE id = :id"), {"id": issued.id}
                )
            assert failure.value.orig.diag.constraint_name == "invoice_issued_immutable"
        for statement in (
            "DELETE FROM invoices WHERE id = :id",
            "TRUNCATE invoices, payments, refunds, communications, "
            "manual_reviews, manual_review_events, financial_idempotency_records",
        ):
            with pytest.raises(IntegrityError) as failure, session.begin_nested():
                session.execute(text(statement), {"id": issued.id})
            assert failure.value.orig.diag.constraint_name == "invoice_issued_immutable"
        with pytest.raises(IntegrityError) as restricted, session.begin_nested():
            session.execute(text("DELETE FROM customers WHERE id = :id"), {"id": refs.customer_id})
        assert restricted.value.orig.diag.constraint_name == "fk_invoices_run_customer"
        assert service.get(run.run_id, issued.id) == issued


def test_unseen_journal_cannot_commit_between_link_validation_and_fk(
    factory, seeded, isolated_journal_engine
):
    run, refs = seeded
    run_id = run.run_id
    lock_key = uuid4().int % (2**63 - 1)
    with factory.begin() as session:
        draft = InvoiceService(session).create_draft(run_id, terms(refs))
        # Run after the production BEFORE trigger and pause before the FK check.
        session.execute(
            text(f"""
            CREATE FUNCTION pause_invoice_link() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                PERFORM pg_advisory_xact_lock({lock_key});
                RETURN NEW;
            END
            $$;
        """)
        )
        session.execute(
            text("""
            CREATE TRIGGER zz_pause_invoice_link BEFORE UPDATE ON invoices FOR EACH ROW
            EXECUTE FUNCTION pause_invoice_link();
        """)
        )
    waiting = Queue()

    def try_link(journal_id):
        with factory() as session:
            session.execute(text("SET LOCAL lock_timeout = '7s'"))
            waiting.put(session.scalar(text("SELECT pg_backend_pid()")))
            with pytest.raises(IntegrityError) as failure:
                session.execute(LINK_INVOICE, {"journal": journal_id, "id": draft.id})
                session.commit()
            assert failure.value.orig.diag.constraint_name == "fk_invoices_run_journal"

    with ThreadPoolExecutor(max_workers=1) as pool, factory() as writer:
        writer_pid = writer.scalar(text("SELECT pg_backend_pid()"))
        writer.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock_key})
        journal = (
            JournalPostingService(writer)
            .post(
                Posting(pair(101, "1100", "4000"), transaction_type="invoice").request(
                    run_id, run.accounts
                )
            )
            .transaction
        )
        future = pool.submit(try_link, journal.id)
        try:
            waiter_pid = waiting.get(timeout=5)
            deadline = monotonic() + 4
            with isolated_journal_engine.connect() as observer:
                while not future.done():
                    blockers = observer.scalar(
                        text("SELECT pg_blocking_pids(:pid)"), {"pid": waiter_pid}
                    )
                    if writer_pid in blockers:
                        break
                    if monotonic() >= deadline:
                        pytest.fail(
                            "The link neither failed nor reached the synchronization trigger"
                        )
                    sleep(0.01)
            writer.commit()
            future.result(timeout=8)
        finally:
            writer.rollback()
    with factory() as session:
        assert InvoiceService(session).get(run_id, draft.id) == draft


@pytest.mark.parametrize("boundary", ["journal", "invoice"])
def test_failed_issue_rolls_back_journal_and_preserves_caller_work(
    factory, seeded, monkeypatch, boundary
):
    run, refs = seeded
    with factory.begin() as session:
        service = InvoiceService(session)
        draft = service.create_draft(run.run_id, terms(refs))
        caller_record = service.create_draft(run.run_id, terms(refs, "UNRELATED"))

        with monkeypatch.context() as faults:
            if boundary == "journal":
                add_entries = JournalRepository.add_entries

                def corrupt_lines(repo, entries):
                    entries[0].amount_cents += 1
                    add_entries(repo, entries)

                faults.setattr(JournalRepository, "add_entries", corrupt_lines)
                expected = InvalidJournalPostingError
            else:
                flush = InvoiceRepository.flush

                def corrupt_link(repo):
                    invoice = next(row for row in session.dirty if isinstance(row, Invoice))
                    with session.no_autoflush:
                        assert journal_counts(session) == (1, 2)
                    invoice.journal_transaction_id = uuid4()
                    flush(repo)

                faults.setattr(InvoiceRepository, "flush", corrupt_link)
                expected = IntegrityError
            with pytest.raises(expected) as rejected:
                service.issue(run.run_id, draft.id)
            if boundary == "invoice":
                assert rejected.value.orig.diag.constraint_name == "fk_invoices_run_journal"

        assert service.get(run.run_id, draft.id) == draft
        assert journal_counts(session) == (0, 0)
        reconcile(session, run)

    with factory() as session:
        assert InvoiceService(session).get(run.run_id, caller_record.id) == caller_record
        assert InvoiceService(session).get(run.run_id, draft.id) == draft
        assert journal_counts(session) == (0, 0)


def test_outer_rollback_discards_issuance_and_allows_retry(factory, seeded):
    run, refs = seeded
    with factory.begin() as session:
        draft = InvoiceService(session).create_draft(run.run_id, terms(refs))
    with factory() as caller, factory() as reader:
        service = InvoiceService(caller)
        first = service.issue(run.run_id, draft.id)
        assert InvoiceService(reader).get(run.run_id, draft.id) == draft
        assert journal_counts(reader) == (0, 0)
        caller.rollback()
        assert service.get(run.run_id, draft.id) == draft
        second = service.issue(run.run_id, draft.id)
        assert first.journal_transaction_id != second.journal_transaction_id
        caller.commit()
        assert InvoiceService(reader).get(run.run_id, draft.id) == second
        assert journal_counts(reader) == (1, 2)


def test_concurrent_issue_refreshes_stale_draft_and_posts_once(
    factory, seeded, isolated_journal_engine
):
    run, refs = seeded
    run_id = run.run_id
    with factory.begin() as session:
        draft = InvoiceService(session).create_draft(run_id, terms(refs))
    waiting = Queue()

    def attempt():
        with factory.begin() as session:
            stale = InvoiceRepository(session).get(run_id, draft.id)
            assert stale.status is InvoiceStatus.DRAFT
            session.execute(text("SET LOCAL lock_timeout = '7s'"))
            waiting.put(session.scalar(text("SELECT pg_backend_pid()")))
            with pytest.raises(InvoiceAlreadyIssuedError):
                InvoiceService(session).issue(run_id, draft.id)

    with ThreadPoolExecutor(max_workers=1) as pool, factory() as owner:
        committed = InvoiceService(owner).issue(run_id, draft.id)
        owner_pid = owner.scalar(text("SELECT pg_backend_pid()"))
        future = pool.submit(attempt)
        try:
            waiter_pid = waiting.get(timeout=5)
            deadline = monotonic() + 4
            with isolated_journal_engine.connect() as observer:
                while owner_pid not in observer.scalar(
                    text("SELECT pg_blocking_pids(:pid)"), {"pid": waiter_pid}
                ):
                    if monotonic() >= deadline:
                        pytest.fail("Second issuance did not wait for the run lock")
                    sleep(0.01)
            owner.commit()
            future.result(timeout=8)
        finally:
            owner.rollback()
    run.expected.record(committed.journal_transaction_id, pair(100, "1100", "4000"))
    with factory() as session:
        assert InvoiceService(session).get(run_id, draft.id) == committed
        assert journal_counts(session) == (1, 2)
        reconcile(session, run)
