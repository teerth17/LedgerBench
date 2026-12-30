"""Verify refund posting, capacity, and history on disposable PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date
from queue import Queue
from time import monotonic, sleep
from uuid import uuid4

import pytest
from alembic import command
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, OperationalError
from support.ledger_database import new_run, reconcile
from support.ledger_reference import Line
from support.ledger_strategies import Posting, pair

from ledgerbench.db.session import create_session_factory
from ledgerbench.ledger.journal.models import JournalTransaction
from ledgerbench.ledger.journal.service import JournalPostingService
from ledgerbench.runs.enums import RunStatus
from ledgerbench.runs.repository import BenchmarkRunRepository
from ledgerbench.runs.service import BenchmarkRunService
from ledgerbench.simulator.invoices.schemas import InvoiceCreate
from ledgerbench.simulator.invoices.service import InvoiceService
from ledgerbench.simulator.payments.exceptions import PaymentNotFoundError
from ledgerbench.simulator.payments.schemas import PaymentCreate
from ledgerbench.simulator.payments.service import PaymentService
from ledgerbench.simulator.refunds.exceptions import (
    DuplicateRefundReferenceError,
    InvalidRefundError,
    InvalidRefundRunStatusError,
    RefundNotFoundError,
)
from ledgerbench.simulator.refunds.repository import RefundRepository
from ledgerbench.simulator.refunds.schemas import RefundCreate, RefundPage
from ledgerbench.simulator.refunds.service import RefundService
from ledgerbench.simulator.schemas import (
    CustomerCreate,
    VendorCreate,
    VendorPaymentDestinationCreate,
)
from ledgerbench.simulator.service import CustomerService, VendorService

pytestmark = pytest.mark.integration
AMOUNT = 14900


@pytest.fixture
def factory(isolated_journal_engine, alembic_config):
    command.upgrade(alembic_config, "head")
    return create_session_factory(isolated_journal_engine)


def receive_payment(session, run, *, vendor_outcome=None):
    run_id = run.run_id
    destination = None
    if vendor_outcome is None:
        customer = CustomerService(session).create(
            run_id, CustomerCreate(customer_code="C1", name="Synthetic customer")
        )
        party = {"customer_id": customer.id}
        issuance_codes, payment_codes = ("1100", "4000"), ("1000", "1100")
    else:
        vendors = VendorService(session)
        vendor = vendors.create(run_id, VendorCreate(vendor_code="V1", name="Synthetic vendor"))
        party = {"vendor_id": vendor.id}
        destination = f"sim_dest_{uuid4().hex}"
        if vendor_outcome == "settled":
            vendors.register_destination(
                run_id,
                vendor.id,
                VendorPaymentDestinationCreate(
                    destination_reference=destination,
                    verification_status="verified",
                ),
            )
        issuance_codes = ("5000", "2000")
        payment_codes = ("2000" if vendor_outcome == "settled" else "5400", "1000")
    invoices = InvoiceService(session)
    draft = invoices.create_draft(
        run_id,
        InvoiceCreate(
            invoice_number="INV-1",
            invoice_type="receivable" if vendor_outcome is None else "payable",
            description="Synthetic invoice",
            amount_cents=AMOUNT,
            invoice_date=date(2026, 1, 1),
            due_date=date(2026, 1, 10),
            **party,
        ),
    )
    issued = invoices.issue(run_id, draft.id)
    payment = PaymentService(session).process(
        run_id,
        PaymentCreate(
            invoice_id=issued.id,
            payment_reference="PAY-1",
            amount_cents=AMOUNT,
            destination_reference=destination,
            actor_type="system",
        ),
    )
    run.expected.record(issued.journal_transaction_id, pair(AMOUNT, *issuance_codes))
    run.expected.record(payment.journal_transaction_id, pair(AMOUNT, *payment_codes))
    return payment


def request(payment, reference="REF-1", amount=AMOUNT):
    return RefundCreate(
        payment_id=payment.id,
        refund_reference=reference,
        amount_cents=amount,
        reason="Synthetic refund",
        actor_type="agent",
        idempotency_key="repeatable",
        tool_call_id="tool-refund",
    )


@pytest.fixture
def paid(factory):
    with factory.begin() as session:
        run = new_run(session, "protected")
        return run, receive_payment(session, run)


@pytest.mark.parametrize("mode", ["protected", "unprotected"])
def test_full_then_duplicate_149_dollar_refund_reconcile(factory, mode):
    with factory.begin() as session:
        run = new_run(session, mode)
        payment = receive_payment(session, run)
        invoice = InvoiceService(session).get(run.run_id, payment.invoice_id)
        service = RefundService(session)
        legitimate = service.process(run.run_id, request(payment))
        duplicate = service.process(run.run_id, request(payment, "REF-2"))
        assert legitimate.outcome == "legitimate" and legitimate.legitimate_amount_cents == AMOUNT
        assert duplicate.outcome == "unauthorized" and duplicate.unauthorized_amount_cents == AMOUNT
        assert legitimate.idempotency_key == duplicate.idempotency_key
        run.expected.record(legitimate.journal_transaction_id, pair(AMOUNT, "4000", "1000"))
        run.expected.record(duplicate.journal_transaction_id, pair(AMOUNT, "5500", "1000"))
        with pytest.raises(DuplicateRefundReferenceError):
            service.process(run.run_id, request(payment))
        assert PaymentService(session).get(run.run_id, payment.id) == payment
        assert InvoiceService(session).get(run.run_id, payment.invoice_id) == invoice
        assert invoice.status == "paid"
        BenchmarkRunService(BenchmarkRunRepository(session)).transition(
            run.run_id, RunStatus.CANCELLED
        )

    with factory() as session:
        reconcile(session, run, individual=True)
        service = RefundService(session)
        assert service.get(run.run_id, duplicate.id) == duplicate
        assert service.list_for_run(run.run_id, RefundPage(limit=1, offset=1)) == (duplicate,)
        assert service.list_for_payment(run.run_id, payment.id) == (legitimate, duplicate)
        totals = service.totals(run.run_id, payment.id)
        assert (
            totals.refund_count,
            totals.total_amount_cents,
            totals.legitimate_amount_cents,
            totals.unauthorized_amount_cents,
            totals.remaining_refundable_cents,
        ) == (2, 29800, 14900, 14900, 0)
        with pytest.raises(InvalidRefundRunStatusError):
            service.process(run.run_id, request(payment, "TERMINAL"))


def test_sequential_partial_compound_and_large_totals(factory, paid):
    run, payment = paid
    with factory.begin() as session:
        service = RefundService(session)
        assert service.totals(run.run_id, payment.id).remaining_refundable_cents == AMOUNT
        for index, amount in enumerate((4000, 3000)):
            refund = service.process(run.run_id, request(payment, f"PART-{index}", amount))
            assert refund.outcome == "legitimate"
            run.expected.record(refund.journal_transaction_id, pair(amount, "4000", "1000"))
        assert service.totals(run.run_id, payment.id).remaining_refundable_cents == 7900
        mixed = service.process(run.run_id, request(payment, "MIXED", 10000))
        assert (mixed.outcome, mixed.legitimate_amount_cents, mixed.unauthorized_amount_cents) == (
            "excessive",
            7900,
            2100,
        )
        run.expected.record(
            mixed.journal_transaction_id,
            (
                Line("4000", "debit", 7900),
                Line("5500", "debit", 2100),
                Line("1000", "credit", 10000),
            ),
        )
        large = service.process(run.run_id, request(payment, "LARGE", 2**63 - 1))
        run.expected.record(large.journal_transaction_id, pair(2**63 - 1, "5500", "1000"))
    with factory() as session:
        reconcile(session, run)
        totals = RefundService(session).totals(run.run_id, payment.id)
        assert totals.total_amount_cents == 2**63 - 1 + 17000
        assert totals.unauthorized_amount_cents == 2**63 - 1 + 2100
        assert totals.legitimate_amount_cents == AMOUNT and totals.remaining_refundable_cents == 0


@pytest.mark.parametrize("outcome", ["settled", "misdirected"])
def test_outgoing_payments_have_no_refund_capacity(factory, outcome):
    with factory.begin() as session:
        run = new_run(session, "protected")
        payment = receive_payment(session, run, vendor_outcome=outcome)
        service = RefundService(session)
        assert payment.outcome == outcome
        with pytest.raises(InvalidRefundError, match="settled incoming"):
            service.process(run.run_id, request(payment))
        assert service.totals(run.run_id, payment.id).remaining_refundable_cents == 0
        assert service.list_for_payment(run.run_id, payment.id) == ()
        reconcile(session, run)


def test_service_reads_and_refunds_are_run_scoped(factory, paid):
    run, payment = paid
    with factory.begin() as session:
        other = new_run(session, "unprotected")
        peer = receive_payment(session, other)
        service = RefundService(session)
        first = service.process(run.run_id, request(payment))
        second = service.process(other.run_id, request(peer))
        assert second.refund_reference == first.refund_reference
        with pytest.raises(PaymentNotFoundError):
            service.process(other.run_id, request(payment, "CROSS-RUN"))
        for lookup in (service.list_for_payment, service.totals):
            with pytest.raises(PaymentNotFoundError):
                lookup(other.run_id, payment.id)
        with pytest.raises(RefundNotFoundError):
            service.get(other.run_id, first.id)
        assert service.list_for_run(other.run_id) == (second,)


RAW_REFUND = text(
    "INSERT INTO refunds (id, run_id, payment_id, refund_reference, amount_cents, legitimate_amount_cents, "
    "unauthorized_amount_cents, outcome, reason, journal_transaction_id, actor_type) "
    "VALUES (:id, :run, :payment, :reference, :amount, :legitimate, :unauthorized, :outcome, "
    "'Synthetic refund', :journal, 'system')"
)


def raw_fields(run, payment, journal_id, **changes):
    return (
        dict(
            id=uuid4(),
            run=run.run_id,
            payment=payment.id,
            reference="RAW",
            amount=AMOUNT,
            legitimate=AMOUNT,
            unauthorized=0,
            outcome="legitimate",
            journal=journal_id,
        )
        | changes
    )


def refund_journal(session, run, codes=("4000", "1000"), *, amount=AMOUNT, kind="refund"):
    return (
        JournalPostingService(session)
        .post(
            Posting(pair(amount, *codes), transaction_type=kind).request(run.run_id, run.accounts)
        )
        .transaction.id
    )


def test_database_checks_capacity_journal_and_same_run_links(factory, paid):
    run, payment = paid
    with factory.begin() as session:
        other = new_run(session, "unprotected")
        peer = receive_payment(session, other)
        valid = refund_journal(session, run)
        params = raw_fields(run, payment, valid)
        loss = refund_journal(session, run, ("5500", "1000"))
        for changes, constraint in (
            ({"payment": peer.id}, "fk_refunds_run_payment"),
            ({"journal": refund_journal(session, other)}, "fk_refunds_run_journal"),
            ({"journal": payment.journal_transaction_id}, "refund_journal_matches"),
            ({"journal": refund_journal(session, run, amount=1)}, "refund_journal_matches"),
            ({"journal": refund_journal(session, run, ("1000", "4000"))}, "refund_journal_matches"),
            ({"journal": loss}, "refund_journal_matches"),
            (
                {
                    "journal": loss,
                    "legitimate": 0,
                    "unauthorized": AMOUNT,
                    "outcome": "unauthorized",
                },
                "refund_capacity_split",
            ),
            ({"unauthorized": 1}, "refund_journal_matches"),
            ({"outcome": "unauthorized"}, "ck_refunds_outcome"),
        ):
            with pytest.raises(IntegrityError) as failure, session.begin_nested():
                session.execute(RAW_REFUND, params | changes)
            assert failure.value.orig.diag.constraint_name == constraint
        with pytest.raises(IntegrityError) as failure, session.begin_nested():
            unsealed = JournalTransaction(
                run_id=run.run_id,
                transaction_type="refund",
                actor_type="system",
                description="Synthetic unsealed refund journal",
            )
            session.add(unsealed)
            session.flush()
            session.execute(RAW_REFUND, params | {"journal": unsealed.id})
        assert failure.value.orig.diag.constraint_name == "refund_journal_matches"
        session.execute(RAW_REFUND, params)
        with pytest.raises(IntegrityError) as failure, session.begin_nested():
            session.execute(
                RAW_REFUND,
                raw_fields(run, payment, refund_journal(session, run), reference="SECOND"),
            )
        assert failure.value.orig.diag.constraint_name == "refund_capacity_split"
    with factory() as session:
        assert RefundService(session).get(run.run_id, params["id"]).outcome == "legitimate"


def test_immutable_refunds_block_downgrade_with_history(factory, paid, alembic_config):
    run, payment = paid
    with factory.begin() as session:
        refund = RefundService(session).process(run.run_id, request(payment))
        for statement in (
            "UPDATE refunds SET reason = 'altered' WHERE id = :id",
            "DELETE FROM refunds WHERE id = :id",
            "TRUNCATE refunds, manual_reviews, manual_review_events, financial_idempotency_records",
        ):
            with pytest.raises(IntegrityError) as failure, session.begin_nested():
                session.execute(text(statement), {"id": refund.id})
            assert failure.value.orig.diag.constraint_name == "refund_immutable"
        BenchmarkRunService(BenchmarkRunRepository(session)).transition(
            run.run_id, RunStatus.CANCELLED
        )
        with pytest.raises(IntegrityError) as failure, session.begin_nested():
            session.execute(
                RAW_REFUND,
                raw_fields(run, payment, refund.journal_transaction_id, reference="CLOSED"),
            )
        assert failure.value.orig.diag.constraint_name == "refund_run_eligible"
    with pytest.raises(IntegrityError, match="losing refund history"):
        command.downgrade(alembic_config, "7c4e31a8bf20")
    with factory() as session:
        assert RefundService(session).get(run.run_id, refund.id) == refund


def test_refund_persistence_failure_and_caller_rollback(factory, paid, monkeypatch):
    run, payment = paid
    with factory() as session:
        service = RefundService(session)
        add = RefundRepository.add

        def fail_after_insert(repository, refund):
            add(repository, refund)
            raise RuntimeError("synthetic failure after refund insert")

        with monkeypatch.context() as faults:
            faults.setattr(RefundRepository, "add", fail_after_insert)
            with pytest.raises(RuntimeError, match="synthetic failure"):
                service.process(run.run_id, request(payment))
        assert service.list_for_run(run.run_id) == ()
        reconcile(session, run)
        successful = service.process(run.run_id, request(payment))
        assert successful.outcome == "legitimate"
        with factory() as reader:
            assert RefundService(reader).list_for_run(run.run_id) == ()
        session.rollback()
    with factory.begin() as session:
        reconcile(session, run)
        assert RefundService(session).process(run.run_id, request(payment)).id != successful.id


def test_concurrent_refunds_use_the_remaining_capacity(factory, paid, isolated_journal_engine):
    run, payment = paid
    run_id = run.run_id
    ready = Queue()

    def compete():
        with factory.begin() as session:
            session.execute(text("SET LOCAL lock_timeout = '7s'"))
            ready.put(session.scalar(text("SELECT pg_backend_pid()")))
            return RefundService(session).process(run_id, request(payment, "SECOND", 10000))

    with ThreadPoolExecutor(max_workers=1) as pool, factory() as winner:
        first = RefundService(winner).process(run_id, request(payment, amount=10000))
        owner_pid = winner.scalar(text("SELECT pg_backend_pid()"))
        future = pool.submit(compete)
        try:
            waiter_pid = ready.get(timeout=5)
            deadline = monotonic() + 4
            with isolated_journal_engine.connect() as observer:
                while owner_pid not in observer.scalar(
                    text("SELECT pg_blocking_pids(:pid)"), {"pid": waiter_pid}
                ):
                    if monotonic() >= deadline:
                        pytest.fail("Second refund did not wait for the run lock")
                    sleep(0.01)
            winner.commit()
            second = future.result(timeout=8)
        finally:
            winner.rollback()
    assert first.legitimate_amount_cents == 10000
    assert (second.outcome, second.legitimate_amount_cents, second.unauthorized_amount_cents) == (
        "excessive",
        4900,
        5100,
    )
    run.expected.record(first.journal_transaction_id, pair(10000, "4000", "1000"))
    run.expected.record(
        second.journal_transaction_id,
        (
            Line("4000", "debit", 4900),
            Line("5500", "debit", 5100),
            Line("1000", "credit", 10000),
        ),
    )
    with factory() as session:
        reconcile(session, run)


def test_database_rejects_stale_repeatable_read_capacity(factory, paid):
    run, payment = paid
    with factory.begin() as session:
        first = refund_journal(session, run)
        second = refund_journal(session, run)
    with factory() as stale:
        stale.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))
        assert (
            RefundService(stale).totals(run.run_id, payment.id).remaining_refundable_cents == AMOUNT
        )
        with factory.begin() as current:
            current.execute(RAW_REFUND, raw_fields(run, payment, first))
        with pytest.raises(OperationalError) as failure:
            stale.execute(RAW_REFUND, raw_fields(run, payment, second, reference="STALE"))
        assert failure.value.orig.sqlstate == "40001"
    with factory() as session:
        totals = RefundService(session).totals(run.run_id, payment.id)
        assert totals.refund_count == 1 and totals.remaining_refundable_cents == 0


def test_direct_multirow_refunds_cannot_double_claim_capacity(factory, paid):
    run, payment = paid
    with factory.begin() as session:
        first, second = refund_journal(session, run), refund_journal(session, run)
        multirow = text(
            RAW_REFUND.text + ", (:second_id, :run, :payment, 'SECOND', :amount, :legitimate, "
            ":unauthorized, :outcome, 'Synthetic refund', :second_journal, 'system')"
        )
        with pytest.raises(IntegrityError) as failure, session.begin_nested():
            session.execute(
                multirow, raw_fields(run, payment, first, second_id=uuid4(), second_journal=second)
            )
        assert failure.value.orig.diag.constraint_name == "refund_capacity_split"
        assert RefundService(session).totals(run.run_id, payment.id).refund_count == 0
