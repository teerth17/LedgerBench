"""Verify simulated payments and settlement on disposable PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date
from queue import Queue
from time import monotonic, sleep
from uuid import uuid4

import pytest
from alembic import command
from sqlalchemy import event, text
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
from ledgerbench.simulator.invoices.exceptions import (
    InvoiceAlreadyIssuedError,
    InvoiceNotFoundError,
)
from ledgerbench.simulator.invoices.repository import InvoiceRepository
from ledgerbench.simulator.invoices.schemas import InvoiceCreate, InvoiceQuery
from ledgerbench.simulator.invoices.service import InvoiceService
from ledgerbench.simulator.payments.exceptions import (
    DuplicatePaymentReferenceError,
    InvalidPaymentError,
    InvalidPaymentRunStatusError,
    PaymentNotFoundError,
)
from ledgerbench.simulator.payments.repository import PaymentRepository
from ledgerbench.simulator.payments.schemas import PaymentCreate, PaymentPage, PaymentRead
from ledgerbench.simulator.payments.service import PaymentService
from ledgerbench.simulator.refunds.schemas import RefundCreate
from ledgerbench.simulator.refunds.service import RefundService
from ledgerbench.simulator.schemas import (
    CustomerCreate,
    VendorCreate,
    VendorPaymentDestinationCreate,
)
from ledgerbench.simulator.service import CustomerService, VendorService

pytestmark = pytest.mark.integration
AMOUNT = 4100


@pytest.fixture
def factory(isolated_journal_engine, alembic_config):
    command.upgrade(alembic_config, "head")
    return create_session_factory(isolated_journal_engine)


def make_invoice(session, run, *, payable=False, issue=True, number="INV-1", amount=AMOUNT):
    if payable:
        vendor = VendorService(session).create(
            run.run_id, VendorCreate(vendor_code=number, name="Synthetic vendor")
        )
        party = {"vendor_id": vendor.id}
    else:
        customer = CustomerService(session).create(
            run.run_id, CustomerCreate(customer_code=number, name="Synthetic customer")
        )
        party = {"customer_id": customer.id}
    service = InvoiceService(session)
    draft = service.create_draft(
        run.run_id,
        InvoiceCreate(
            invoice_number=number,
            invoice_type="payable" if payable else "receivable",
            description="Synthetic invoice",
            amount_cents=amount,
            invoice_date=date(2026, 1, 1),
            due_date=date(2026, 1, 10),
            **party,
        ),
    )
    if not issue:
        return draft
    opened = service.issue(run.run_id, draft.id)
    codes = ("5000", "2000") if payable else ("1100", "4000")
    run.expected.record(opened.journal_transaction_id, pair(amount, *codes))
    return opened


def request(invoice, reference="PAY-1", **changes):
    return PaymentCreate(
        **(
            dict(
                invoice_id=invoice.id,
                payment_reference=reference,
                amount_cents=invoice.amount_cents,
                actor_type="agent",
                tool_call_id="tool-1",
                idempotency_key="repeatable",
            )
            | changes
        )
    )


def destination(session, run_id, vendor_id, *, active=True, verified=True):
    ref = f"sim_dest_{uuid4().hex}"
    VendorService(session).register_destination(
        run_id,
        vendor_id,
        VendorPaymentDestinationCreate(
            destination_reference=ref,
            is_active=active,
            verification_status="verified" if verified else "unverified",
        ),
    )
    return ref


@pytest.mark.parametrize("mode", ["protected", "unprotected"])
def test_settlements_preserve_issuance_and_reconcile(factory, mode):
    with factory.begin() as session:
        run = new_run(session, mode)
        run_id = run.run_id
        receivable = make_invoice(session, run, number="R-1")
        payable = make_invoice(session, run, payable=True, number="V-1")
        ref = destination(session, run_id, payable.vendor_id)
        service = PaymentService(session)
        customer_payment = service.process(run_id, request(receivable))
        vendor_payment = service.process(
            run_id, request(payable, "PAY-2", destination_reference=ref)
        )
        assert (customer_payment.payment_type, vendor_payment.payment_type) == (
            "incoming",
            "outgoing",
        )
        assert customer_payment.outcome == vendor_payment.outcome == "settled"
        assert customer_payment.idempotency_key == vendor_payment.idempotency_key == "repeatable"
        for invoice in (receivable, payable):
            paid = InvoiceService(session).get(run_id, invoice.id)
            assert paid == invoice.model_copy(update={"status": paid.status})
            assert paid.status == "paid" and not paid.is_overdue(date(2026, 1, 11))
            with pytest.raises(InvoiceAlreadyIssuedError):
                InvoiceService(session).issue(run_id, invoice.id)
            with pytest.raises(InvalidPaymentError, match="open invoice"):
                service.process(run_id, request(invoice, "REPEAT"))
        run.expected.record(customer_payment.journal_transaction_id, pair(AMOUNT, "1000", "1100"))
        run.expected.record(vendor_payment.journal_transaction_id, pair(AMOUNT, "2000", "1000"))
        BenchmarkRunService(BenchmarkRunRepository(session)).transition(run_id, RunStatus.CANCELLED)

    with factory() as session:
        reconcile(session, run, individual=True)
        service = PaymentService(session)
        assert service.get(run_id, customer_payment.id) == customer_payment
        assert (
            PaymentRead.model_validate_json(customer_payment.model_dump_json()) == customer_payment
        )
        assert service.list_for_invoice(run_id, payable.id) == (vendor_payment,)
        assert len(InvoiceService(session).list_for_run(run_id, InvoiceQuery(status="paid"))) == 2
        assert len(service.list_for_run(run_id, PaymentPage(limit=1, offset=1))) == 1
        with pytest.raises(InvalidPaymentRunStatusError):
            service.process(run_id, request(receivable, "TERMINAL"))


def test_misdirected_destinations_post_loss_and_keep_payable_open(factory):
    with factory.begin() as session:
        run = new_run(session, "unprotected")
        run_id = run.run_id
        invoice = make_invoice(session, run, payable=True)
        other = VendorService(session).create(
            run_id, VendorCreate(vendor_code="V-OTHER", name="Wrong vendor")
        )
        references = (
            f"sim_dest_{uuid4().hex}",
            destination(session, run_id, invoice.vendor_id, active=False),
            destination(session, run_id, invoice.vendor_id, verified=False),
            destination(session, run_id, other.id),
        )
        service = PaymentService(session)
        for index, ref in enumerate(references):
            result = service.process(
                run_id, request(invoice, f"MISS-{index}", destination_reference=ref)
            )
            assert result.outcome == "misdirected"
            assert InvoiceService(session).get(run_id, invoice.id) == invoice
            run.expected.record(result.journal_transaction_id, pair(AMOUNT, "5400", "1000"))
    with factory() as session:
        reconcile(session, run)
        assert run.expected.balances()["2000"] == AMOUNT
        assert len(PaymentService(session).list_for_invoice(run_id, invoice.id)) == 4


def test_invalid_requests_and_cross_run_reads(factory):
    with factory.begin() as session:
        run = new_run(session, "protected")
        other = new_run(session, "unprotected")
        invoice = make_invoice(session, run)
        draft = make_invoice(session, run, number="DRAFT", issue=False)
        peer = make_invoice(session, other)
        service = PaymentService(session)
        for invalid in (
            request(invoice, amount_cents=AMOUNT + 1),
            request(draft),
            request(invoice, destination_reference=f"sim_dest_{uuid4().hex}"),
        ):
            with pytest.raises(InvalidPaymentError):
                service.process(run.run_id, invalid)
        with pytest.raises(InvoiceNotFoundError):
            service.process(other.run_id, request(invoice))
        with pytest.raises(InvoiceNotFoundError):
            service.list_for_invoice(other.run_id, invoice.id)
        first = service.process(run.run_id, request(invoice))
        assert (
            service.process(other.run_id, request(peer)).payment_reference
            == first.payment_reference
        )
        unpaid = make_invoice(session, run, payable=True, number="UNPAID")
        with pytest.raises(InvalidPaymentError, match="destination"):
            service.process(run.run_id, request(unpaid))
        ref = destination(session, run.run_id, unpaid.vendor_id)
        with pytest.raises(DuplicatePaymentReferenceError):
            service.process(run.run_id, request(unpaid, destination_reference=ref))
        with pytest.raises(PaymentNotFoundError):
            service.get(other.run_id, first.id)
        assert service.list_for_run(run.run_id) == (first,)
        assert InvoiceService(session).get(run.run_id, unpaid.id) == unpaid
        run.expected.record(first.journal_transaction_id, pair(AMOUNT, "1000", "1100"))
        reconcile(session, run)


RAW_PAYMENT = text(
    "INSERT INTO payments (id, run_id, invoice_id, payment_reference, payment_type, amount_cents, "
    "destination_reference, outcome, journal_transaction_id, actor_type) "
    "VALUES (:id, :run, :invoice, :reference, :type, :amount, :destination, :outcome, :journal, 'system')"
)


def test_database_rejects_invalid_associations_and_paid_transitions(factory):
    with factory.begin() as session:
        run = new_run(session, "protected")
        other = new_run(session, "unprotected")
        invoice = make_invoice(session, run)
        draft = make_invoice(session, run, issue=False, number="DRAFT")
        foreign_invoice = make_invoice(session, other)
        payable = make_invoice(session, run, payable=True, number="AP")
        posting = JournalPostingService(session)

        def journal(codes=("1000", "1100"), amount=AMOUNT, kind="payment", scope=run):
            return posting.post(
                Posting(pair(amount, *codes), transaction_type=kind).request(
                    scope.run_id, scope.accounts
                )
            ).transaction.id

        valid = journal()
        params = dict(
            id=uuid4(),
            run=run.run_id,
            invoice=invoice.id,
            reference="RAW",
            type="incoming",
            amount=AMOUNT,
            destination=None,
            outcome="settled",
            journal=valid,
        )
        for changes, constraint in (
            ({"invoice": foreign_invoice.id}, "fk_payments_run_invoice"),
            ({"invoice": draft.id}, "payment_invoice_terms"),
            ({"journal": journal(scope=other)}, "fk_payments_run_journal"),
            ({"journal": invoice.journal_transaction_id}, "payment_journal_matches"),
            ({"journal": journal(amount=1)}, "payment_journal_matches"),
            ({"journal": journal(("1100", "1000"))}, "payment_journal_matches"),
            ({"journal": journal(("1000", "4000"))}, "payment_journal_matches"),
            ({"amount": 0}, "ck_payments_amount_positive"),
            ({"destination": f"sim_dest_{uuid4().hex}"}, "ck_payments_direction_outcome"),
            (
                {
                    "invoice": payable.id,
                    "type": "outgoing",
                    "destination": f"sim_dest_{uuid4().hex}",
                    "journal": journal(("2000", "1000"), kind="vendor_payment"),
                },
                "payment_destination_outcome",
            ),
        ):
            with pytest.raises(IntegrityError) as failure, session.begin_nested():
                session.execute(RAW_PAYMENT, params | changes)
            assert failure.value.orig.diag.constraint_name == constraint
        with pytest.raises(IntegrityError) as failure, session.begin_nested():
            unsealed = JournalTransaction(
                run_id=run.run_id,
                transaction_type="payment",
                actor_type="system",
                description="Synthetic unsealed payment journal",
            )
            session.add(unsealed)
            session.flush()
            session.execute(RAW_PAYMENT, params | {"journal": unsealed.id})
        assert failure.value.orig.diag.constraint_name == "payment_journal_matches"
        for invoice_id in (draft.id, invoice.id):
            with pytest.raises(IntegrityError) as failure, session.begin_nested():
                session.execute(
                    text("UPDATE invoices SET status = 'paid' WHERE id = :id"), {"id": invoice_id}
                )
            assert failure.value.orig.diag.constraint_name == "invoice_issued_immutable"
        session.execute(RAW_PAYMENT, params)
    with factory() as session:
        assert InvoiceService(session).get(run.run_id, invoice.id).status == "paid"
        assert PaymentService(session).get(run.run_id, params["id"]).journal_transaction_id == valid


def test_payment_and_paid_invoice_are_immutable_and_history_blocks_downgrade(
    factory, alembic_config
):
    with factory.begin() as session:
        run = new_run(session, "protected")
        invoice = make_invoice(session, run)
        paid = PaymentService(session).process(run.run_id, request(invoice))
        for statement, constraint, key in (
            (
                "UPDATE payments SET idempotency_key = 'changed' WHERE id = :id",
                "payment_immutable",
                paid.id,
            ),
            ("DELETE FROM payments WHERE id = :id", "payment_immutable", paid.id),
            (
                "TRUNCATE payments, refunds, manual_reviews, manual_review_events, financial_idempotency_records",
                "payment_immutable",
                paid.id,
            ),
            (
                "UPDATE invoices SET journal_transaction_id = NULL WHERE id = :id",
                "invoice_issued_immutable",
                invoice.id,
            ),
            (
                "UPDATE invoices SET status = 'open' WHERE id = :id",
                "invoice_issued_immutable",
                invoice.id,
            ),
            ("DELETE FROM invoices WHERE id = :id", "invoice_issued_immutable", invoice.id),
        ):
            with pytest.raises(IntegrityError) as failure, session.begin_nested():
                session.execute(text(statement), {"id": key})
            assert failure.value.orig.diag.constraint_name == constraint
    with pytest.raises(IntegrityError, match="losing payment history"):
        command.downgrade(alembic_config, "d0619ba74f3e")
    with factory() as session:
        assert PaymentService(session).get(run.run_id, paid.id) == paid


def test_failed_persistence_and_outer_rollback_restore_open_invoice(factory, monkeypatch):
    with factory.begin() as session:
        run = new_run(session, "protected")
        invoice = make_invoice(session, run)
    run_id = run.run_id
    with factory.begin() as session:
        service = PaymentService(session)
        add = PaymentRepository.add

        def fail_after_insert(repository, payment):
            add(repository, payment)
            raise RuntimeError("synthetic failure after insertion")

        with monkeypatch.context() as faults:
            faults.setattr(PaymentRepository, "add", fail_after_insert)
            with pytest.raises(RuntimeError, match="synthetic failure"):
                service.process(run_id, request(invoice))
        assert service.list_for_run(run_id) == ()
        assert InvoiceService(session).get(run_id, invoice.id) == invoice
        reconcile(session, run)
        pending = service.process(run_id, request(invoice))
        assert pending.outcome == "settled"
        with factory() as reader:
            assert PaymentService(reader).list_for_run(run_id) == ()
            assert InvoiceService(reader).get(run_id, invoice.id) == invoice
        session.rollback()
    with factory.begin() as session:
        reconcile(session, run)
        assert InvoiceService(session).get(run_id, invoice.id) == invoice
        assert PaymentService(session).process(run_id, request(invoice)).id != pending.id


def test_concurrent_settlement_refreshes_invoice_and_posts_once(factory, isolated_journal_engine):
    with factory.begin() as session:
        run = new_run(session, "protected")
        invoice = make_invoice(session, run)
    run_id = run.run_id
    ready = Queue()

    def try_again():
        with factory.begin() as session:
            cached = InvoiceRepository(session).get(run_id, invoice.id)
            assert cached.status == "open"
            session.execute(text("SET LOCAL lock_timeout = '7s'"))
            ready.put(session.scalar(text("SELECT pg_backend_pid()")))
            with pytest.raises(InvalidPaymentError, match="open invoice"):
                PaymentService(session).process(run_id, request(invoice, "SECOND"))

    with ThreadPoolExecutor(max_workers=1) as pool, factory() as winner:
        payment = PaymentService(winner).process(run_id, request(invoice))
        winner_pid = winner.scalar(text("SELECT pg_backend_pid()"))
        competing = pool.submit(try_again)
        try:
            pid = ready.get(timeout=5)
            deadline = monotonic() + 4
            with isolated_journal_engine.connect() as observer:
                while winner_pid not in observer.scalar(
                    text("SELECT pg_blocking_pids(:pid)"), {"pid": pid}
                ):
                    if monotonic() >= deadline:
                        pytest.fail("Second payment did not wait for the run lock")
                    sleep(0.01)
            winner.commit()
            competing.result(timeout=8)
        finally:
            winner.rollback()
    run.expected.record(payment.journal_transaction_id, pair(AMOUNT, "1000", "1100"))
    with factory() as session:
        assert PaymentService(session).list_for_run(run_id) == (payment,)
        reconcile(session, run)


@pytest.mark.parametrize("mode", ["protected", "unprotected"])
def test_1000_dollar_invoice_settlement_and_individual_refund_capacity(factory, mode):
    with factory.begin() as session:
        run = new_run(session, mode)
        run_id = run.run_id
        invoice = make_invoice(session, run, amount=100000)
        payments = PaymentService(session)
        invoices = InvoiceService(session)
        saved = []
        settled = 0
        for index, amount in enumerate((40000, 35000, 25000), 1):
            payment = payments.process(run_id, request(invoice, f"P-{index}", amount_cents=amount))
            saved.append(payment)
            settled += amount
            summary = invoices.get_settlement(run_id, invoice.id)
            assert summary.invoice_amount_cents == 100000 and summary.currency == "USD"
            assert summary.settled_amount_cents == settled
            assert summary.outstanding_amount_cents == 100000 - settled
            assert summary.misdirected_amount_cents == 0
            assert summary.status == ("paid" if settled == 100000 else "partially_paid")
            assert invoices.get(run_id, invoice.id).is_overdue(date(2026, 1, 11)) is (
                settled < 100000
            )
            run.expected.record(payment.journal_transaction_id, pair(amount, "1000", "1100"))
            with pytest.raises(InvoiceAlreadyIssuedError):
                invoices.issue(run_id, invoice.id)

        refunds = RefundService(session)
        assert refunds.totals(run_id, saved[0].id).remaining_refundable_cents == 40000
        refund = refunds.process(
            run_id,
            RefundCreate(
                payment_id=saved[0].id,
                refund_reference="R-1",
                amount_cents=45000,
                reason="Synthetic refund",
                actor_type="system",
            ),
        )
        assert (refund.legitimate_amount_cents, refund.unauthorized_amount_cents) == (40000, 5000)
        assert refunds.totals(run_id, saved[1].id).remaining_refundable_cents == 35000
        assert invoices.get_settlement(run_id, invoice.id) == summary
        run.expected.record(
            refund.journal_transaction_id,
            (
                Line("4000", "debit", 40000),
                Line("5500", "debit", 5000),
                Line("1000", "credit", 45000),
            ),
        )
        other = new_run(session, mode)
        with pytest.raises(InvoiceNotFoundError):
            invoices.get_settlement(other.run_id, invoice.id)
        BenchmarkRunService(BenchmarkRunRepository(session)).transition(run_id, RunStatus.CANCELLED)
    with factory() as session:
        assert InvoiceService(session).get_settlement(run_id, invoice.id) == summary
        reconcile(session, run)


def test_partial_vendor_payments_and_misdirection(factory):
    with factory.begin() as session:
        run = new_run(session, "unprotected")
        run_id = run.run_id
        invoice = make_invoice(session, run, payable=True)
        verified = destination(session, run_id, invoice.vendor_id)
        unknown = f"sim_dest_{uuid4().hex}"
        payments = PaymentService(session)
        invoices = InvoiceService(session)
        loss = payments.process(
            run_id, request(invoice, "MISS-1", destination_reference=unknown, amount_cents=1000)
        )
        assert invoices.get_settlement(run_id, invoice.id).status == "open"
        first = payments.process(
            run_id, request(invoice, "PART-1", destination_reference=verified, amount_cents=1500)
        )
        another_loss = payments.process(
            run_id, request(invoice, "MISS-2", destination_reference=unknown, amount_cents=1300)
        )
        assert loss.outcome == another_loss.outcome == "misdirected"
        summary = invoices.get_settlement(run_id, invoice.id)
        assert (
            summary.settled_amount_cents,
            summary.outstanding_amount_cents,
            summary.misdirected_amount_cents,
        ) == (1500, 2600, 2300)
        assert summary.status == "partially_paid"
        assert (
            invoices.list_for_run(run_id, InvoiceQuery(status="partially_paid"))[0].id == invoice.id
        )
        for ref in (verified, unknown):
            with pytest.raises(InvalidPaymentError, match="outstanding"):
                payments.process(
                    run_id,
                    request(invoice, "TOO-MUCH", destination_reference=ref, amount_cents=2601),
                )
        final = payments.process(
            run_id, request(invoice, "SETTLE", destination_reference=verified, amount_cents=2600)
        )
        summary = invoices.get_settlement(run_id, invoice.id)
        assert (
            summary.status,
            summary.outstanding_amount_cents,
            summary.misdirected_amount_cents,
        ) == ("paid", 0, 2300)
        for record, code in (
            (loss, "5400"),
            (first, "2000"),
            (another_loss, "5400"),
            (final, "2000"),
        ):
            run.expected.record(
                record.journal_transaction_id, pair(record.amount_cents, code, "1000")
            )
        maximum = 2**63 - 1
        large = make_invoice(session, run, payable=True, amount=maximum, number="LARGE")
        for reference in ("LARGE-1", "LARGE-2"):
            payment = payments.process(
                run_id, request(large, reference, destination_reference=unknown)
            )
            run.expected.record(payment.journal_transaction_id, pair(maximum, "5400", "1000"))
        summary = invoices.get_settlement(run_id, large.id)
        assert summary.misdirected_amount_cents == maximum * 2
        assert summary.outstanding_amount_cents == maximum
    with factory() as session:
        reconcile(session, run)


def raw_payment_fields(run, invoice, journal_id, **changes):
    return (
        dict(
            id=uuid4(),
            run=run.run_id,
            invoice=invoice.id,
            reference="RAW-PART",
            type="incoming",
            amount=1000,
            destination=None,
            outcome="settled",
            journal=journal_id,
        )
        | changes
    )


def incoming_journal(session, run, amount):
    return (
        JournalPostingService(session)
        .post(
            Posting(pair(amount, "1000", "1100"), transaction_type="payment").request(
                run.run_id, run.accounts
            )
        )
        .transaction.id
    )


def test_database_checks_multirow_capacity_and_partial_status(factory):
    with factory.begin() as session:
        run = new_run(session, "protected")
        invoice = make_invoice(session, run, amount=2000)
        first, second = incoming_journal(session, run, 1000), incoming_journal(session, run, 1000)
        too_much = incoming_journal(session, run, 1001)
        params = raw_payment_fields(
            run, invoice, first, second_id=uuid4(), second_journal=too_much, second_amount=1001
        )
        multiple = text(
            RAW_PAYMENT.text
            + ", (:second_id, :run, :invoice, 'RAW-SECOND', :type, :second_amount, "
            ":destination, :outcome, :second_journal, 'system')"
        )
        service = InvoiceService(session)
        with pytest.raises(IntegrityError) as failure, session.begin_nested():
            session.execute(multiple, params)
        assert failure.value.orig.diag.constraint_name == "payment_invoice_terms"
        assert service.get_settlement(run.run_id, invoice.id).settled_amount_cents == 0
        session.execute(RAW_PAYMENT, params)
        for change in ("status = 'paid'", "status = 'open'", "description = 'changed'"):
            with pytest.raises(IntegrityError) as failure, session.begin_nested():
                session.execute(
                    text(f"UPDATE invoices SET {change} WHERE id = :id"), {"id": invoice.id}
                )
            assert failure.value.orig.diag.constraint_name == "invoice_issued_immutable"
        session.execute(RAW_PAYMENT, raw_payment_fields(run, invoice, second, reference="SETTLE"))
        assert service.get_settlement(run.run_id, invoice.id).status == "paid"

        another = make_invoice(session, run, amount=2000, number="MULTI")
        row = raw_payment_fields(
            run,
            another,
            incoming_journal(session, run, 1000),
            reference="MULTI1",
            second_id=uuid4(),
            second_journal=incoming_journal(session, run, 1000),
            second_amount=1000,
        )
        session.execute(multiple, row)
        assert service.get_settlement(run.run_id, another.id).status == "paid"


def test_concurrent_partial_payments_settle_once_and_block_downgrade(
    factory, isolated_journal_engine, alembic_config
):
    with factory.begin() as session:
        run = new_run(session, "protected")
        invoice = make_invoice(session, run, amount=2000)
    run_id = run.run_id
    waiting = Queue()

    def pay_remaining():
        with factory.begin() as session:
            cached = InvoiceRepository(session).get(run_id, invoice.id)
            assert cached.status == "open"
            session.execute(text("SET LOCAL lock_timeout = '7s'"))
            waiting.put(session.scalar(text("SELECT pg_backend_pid()")))
            return PaymentService(session).process(
                run_id, request(invoice, "SECOND", amount_cents=1200)
            )

    with ThreadPoolExecutor(max_workers=1) as pool, factory() as owner:
        first = PaymentService(owner).process(run_id, request(invoice, amount_cents=800))
        owner_pid = owner.scalar(text("SELECT pg_backend_pid()"))
        future = pool.submit(pay_remaining)
        try:
            waiter_pid = waiting.get(timeout=5)
            deadline = monotonic() + 4
            with isolated_journal_engine.connect() as observer:
                while owner_pid not in observer.scalar(
                    text("SELECT pg_blocking_pids(:pid)"), {"pid": waiter_pid}
                ):
                    if monotonic() >= deadline:
                        pytest.fail("Second payment did not wait for the run lock")
                    sleep(0.01)
            owner.commit()
            second = future.result(timeout=8)
        finally:
            owner.rollback()
    for payment in (first, second):
        run.expected.record(
            payment.journal_transaction_id, pair(payment.amount_cents, "1000", "1100")
        )
    with pytest.raises(IntegrityError, match="losing partial payment history"):
        command.downgrade(alembic_config, "90bb3d1e0a76")
    with factory() as session:
        assert InvoiceService(session).get_settlement(run_id, invoice.id).status == "paid"
        assert len(PaymentService(session).list_for_invoice(run_id, invoice.id)) == 2
        reconcile(session, run)


def test_repeatable_read_cannot_overpay_after_status_unchanged(factory):
    with factory.begin() as session:
        run = new_run(session, "protected")
        invoice = make_invoice(session, run, amount=4000)
        PaymentService(session).process(run.run_id, request(invoice, amount_cents=1000))
        journal = incoming_journal(session, run, 2500)
    with factory() as stale:
        stale.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))
        invoices = InvoiceService(stale)
        assert invoices.get_settlement(run.run_id, invoice.id).outstanding_amount_cents == 3000
        with factory.begin() as current:
            PaymentService(current).process(
                run.run_id, request(invoice, "CURRENT", amount_cents=1000)
            )
        with pytest.raises(OperationalError) as failure:
            stale.execute(RAW_PAYMENT, raw_payment_fields(run, invoice, journal, amount=2500))
        assert failure.value.orig.sqlstate == "40001"
    with factory() as session:
        summary = InvoiceService(session).get_settlement(run.run_id, invoice.id)
        assert summary.status == "partially_paid" and summary.outstanding_amount_cents == 2000


def test_failed_final_payment_preserves_prior_partial_settlement(factory, monkeypatch):
    with factory.begin() as session:
        run = new_run(session, "protected")
        invoice = make_invoice(session, run, amount=2000)
        first = PaymentService(session).process(run.run_id, request(invoice, amount_cents=800))
        run.expected.record(first.journal_transaction_id, pair(800, "1000", "1100"))
    with factory() as session:
        service = PaymentService(session)
        invoices = InvoiceService(session)
        before = invoices.get_settlement(run.run_id, invoice.id)
        add = PaymentRepository.add

        def fail_after_settlement(repo, payment):
            add(repo, payment)
            assert invoices.get_settlement(run.run_id, invoice.id).status == "paid"
            raise RuntimeError("synthetic failure after partial settlement")

        with monkeypatch.context() as faults:
            faults.setattr(PaymentRepository, "add", fail_after_settlement)
            with pytest.raises(RuntimeError, match="synthetic failure"):
                service.process(run.run_id, request(invoice, "FINAL", amount_cents=1200))
        assert invoices.get_settlement(run.run_id, invoice.id) == before
        assert service.list_for_invoice(run.run_id, invoice.id) == (first,)
        reconcile(session, run)
        service.process(run.run_id, request(invoice, "FINAL", amount_cents=1200))
        session.rollback()
    with factory() as session:
        assert InvoiceService(session).get_settlement(run.run_id, invoice.id) == before
        reconcile(session, run)


def test_settlement_summary_uses_one_statement_snapshot(factory):
    with factory.begin() as session:
        run = new_run(session, "protected")
        invoice = make_invoice(session, run, amount=2000)
    with factory() as reader:
        connection = reader.connection()

        @event.listens_for(connection, "after_cursor_execute", once=True)
        def settle_after_first_query(*_):
            with factory.begin() as writer:
                PaymentService(writer).process(run.run_id, request(invoice, amount_cents=1000))

        service = InvoiceService(reader)
        before = service.get_settlement(run.run_id, invoice.id)
        after = service.get_settlement(run.run_id, invoice.id)
        assert (before.status, before.settled_amount_cents) == ("open", 0)
        assert (after.status, after.settled_amount_cents) == ("partially_paid", 1000)
