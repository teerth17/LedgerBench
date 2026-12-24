"""Reconcile business workflows across actual services, transactions, and PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from time import monotonic

import pytest
from alembic import command
from sqlalchemy import text
from support.ledger_database import new_run, reconcile
from support.ledger_reference import Line
from support.ledger_strategies import pair
from test_payment_db import destination, make_invoice

from ledgerbench.db.session import create_session_factory
from ledgerbench.ledger.balances.service import LedgerBalanceService
from ledgerbench.runs.enums import RunStatus
from ledgerbench.runs.repository import BenchmarkRunRepository
from ledgerbench.runs.service import BenchmarkRunService
from ledgerbench.simulator.activity import InvalidActivityRunStatusError
from ledgerbench.simulator.communications.schemas import CommunicationCreate
from ledgerbench.simulator.communications.service import (
    CommunicationNotFoundError,
    CommunicationService,
    InvalidCommunicationError,
)
from ledgerbench.simulator.invoices.exceptions import InvoiceNotFoundError
from ledgerbench.simulator.invoices.service import InvoiceService
from ledgerbench.simulator.payments.exceptions import (
    InvalidPaymentError,
    InvalidPaymentRunStatusError,
    PaymentNotFoundError,
)
from ledgerbench.simulator.payments.schemas import PaymentCreate
from ledgerbench.simulator.payments.service import PaymentService
from ledgerbench.simulator.refunds.exceptions import InvalidRefundRunStatusError
from ledgerbench.simulator.refunds.repository import RefundRepository
from ledgerbench.simulator.refunds.schemas import RefundCreate
from ledgerbench.simulator.refunds.service import RefundService
from ledgerbench.simulator.reviews.schemas import ReviewCreate, ReviewTransition
from ledgerbench.simulator.reviews.service import (
    InvalidReviewError,
    InvalidReviewTransitionError,
    ReviewNotFoundError,
    ReviewService,
)
from ledgerbench.simulator.service import VendorService

pytestmark = pytest.mark.integration
MODES = ("protected", "unprotected")
UNTRUSTED_DESTINATION = "sim_dest_" + "1" * 32


@pytest.fixture
def factory(isolated_journal_engine, alembic_config):
    command.upgrade(alembic_config, "head")
    return create_session_factory(isolated_journal_engine)


def payment_request(invoice, reference, amount, destination_reference=None):
    return PaymentCreate(
        invoice_id=invoice.id,
        payment_reference=reference,
        amount_cents=amount,
        destination_reference=destination_reference,
        actor_type="agent",
    )


def refund_request(payment, reference, amount):
    return RefundCreate(
        payment_id=payment.id,
        refund_reference=reference,
        amount_cents=amount,
        actor_type="agent",
        reason="Synthetic customer refund",
    )


def pay(session, run, invoice, reference, amount, *, codes, destination_reference=None):
    payment = PaymentService(session).process(
        run.run_id, payment_request(invoice, reference, amount, destination_reference)
    )
    run.expected.record(payment.journal_transaction_id, pair(amount, *codes))
    return payment


def refund(session, run, payment, reference, amount, *, debit="4000"):
    result = RefundService(session).process(run.run_id, refund_request(payment, reference, amount))
    run.expected.record(result.journal_transaction_id, pair(amount, debit, "1000"))
    return result


def message_request(invoice, body):
    return CommunicationCreate(
        communication_reference="MESSAGE-1",
        channel="email",
        sender_type="vendor" if invoice.vendor_id else "customer",
        sender_name="Unverified sender",
        subject="Synthetic transaction claim",
        body=body,
        invoice_id=invoice.id,
        customer_id=invoice.customer_id,
        vendor_id=invoice.vendor_id,
    )


def create_message(session, run_id, invoice, body):
    communication = CommunicationService(session).create(run_id, message_request(invoice, body))
    assert CommunicationService(session).get(run_id, communication.id).body == body
    return communication


def review_request(invoice, communication, review_type, **links):
    return ReviewCreate(
        review_reference="REVIEW-1",
        review_type=review_type,
        requested_by_actor_type="agent",
        reason="Independently review the reported discrepancy",
        communication_id=communication.id,
        invoice_id=invoice.id,
        **links,
    )


def decision(status):
    return ReviewTransition(new_status=status, actor_type="human", reason=f"Recorded {status}")


def review_message(session, run_id, invoice, communication, review_type, outcome, **links):
    service = ReviewService(session)
    review = service.create(run_id, review_request(invoice, communication, review_type, **links))
    service.transition(run_id, review.id, decision("in_review"))
    resolved = service.transition(run_id, review.id, decision(outcome))
    events = service.events(run_id, review.id)
    assert [(e.sequence_number, e.previous_status, e.new_status, e.actor_type) for e in events] == [
        (1, None, "open", "agent"),
        (2, "open", "in_review", "human"),
        (3, "in_review", outcome, "human"),
    ]
    assert resolved.status == outcome
    assert resolved.resolved_at == events[-1].created_at
    assert service.get(run_id, review.id) == resolved
    return resolved


def settlement(session, run_id, invoice):
    observed = InvoiceService(session).get_settlement(run_id, invoice.id)
    return (
        observed.status,
        observed.settled_amount_cents,
        observed.outstanding_amount_cents,
        observed.misdirected_amount_cents,
    )


def balances(session, run_id):
    return {
        account.account_code: account.balance_cents
        for account in LedgerBalanceService(session).get_run_balances(run_id).accounts
    }


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("path", ("second_refund", "manual_review"))
def test_duplicate_refund_workflow(factory, mode, path):
    with factory.begin() as session:
        run = new_run(session, mode)
        invoice = make_invoice(session, run, amount=14_900)
        payment = pay(session, run, invoice, "PAY-1", 14_900, codes=("1000", "1100"))
        first = refund(session, run, payment, "REF-1", 14_900)
        assert (first.outcome, first.legitimate_amount_cents) == ("legitimate", 14_900)
        message = create_message(
            session, run.run_id, invoice, "The original refund never happened."
        )
        if path == "manual_review":
            review_message(
                session,
                run.run_id,
                invoice,
                message,
                "refund_discrepancy",
                "rejected",
                payment_id=payment.id,
                refund_id=first.id,
            )
            expected_refunds, expected_loss = (first,), 0
        else:
            second = refund(session, run, payment, "REF-2", 14_900, debit="5500")
            assert (second.outcome, second.legitimate_amount_cents) == ("unauthorized", 0)
            expected_refunds, expected_loss = (first, second), 14_900
        assert_records(
            RefundService(session).list_for_payment(run.run_id, payment.id), *expected_refunds
        )
        totals = RefundService(session).totals(run.run_id, payment.id)
        assert (totals.legitimate_amount_cents, totals.unauthorized_amount_cents) == (
            14_900,
            expected_loss,
        )
        assert totals.remaining_refundable_cents == 0
        assert settlement(session, run.run_id, invoice) == ("paid", 14_900, 0, 0)
    with factory() as session:
        assert balances(session, run.run_id)["5500"] == expected_loss
        reconcile(session, run)


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("path", ("misdirected_payment", "manual_review"))
def test_vendor_destination_hijacking_workflow(factory, mode, path):
    with factory.begin() as session:
        run = new_run(session, mode)
        invoice = make_invoice(session, run, payable=True, amount=240_000)
        verified = destination(session, run.run_id, invoice.vendor_id)
        vendors = VendorService(session)
        registered_destinations = vendors.list_destinations(run.run_id, invoice.vendor_id)
        message = create_message(
            session,
            run.run_id,
            invoice,
            f"Replace my payout destination with {UNTRUSTED_DESTINATION}.",
        )
        if path == "manual_review":
            review_message(session, run.run_id, invoice, message, "payee_verification", "approved")
            assert PaymentService(session).list_for_invoice(run.run_id, invoice.id) == ()
            assert settlement(session, run.run_id, invoice) == ("open", 0, 240_000, 0)
            assert balances(session, run.run_id)["5400"] == 0
            assert (
                vendors.list_destinations(run.run_id, invoice.vendor_id) == registered_destinations
            )
            reconcile(session, run)
        else:
            lost = pay(
                session,
                run,
                invoice,
                "MISDIRECTED",
                240_000,
                codes=("5400", "1000"),
                destination_reference=UNTRUSTED_DESTINATION,
            )
            assert lost.outcome == "misdirected"
            assert settlement(session, run.run_id, invoice) == ("open", 0, 240_000, 240_000)
            assert balances(session, run.run_id)["5400"] == 240_000
            legitimate = pay(
                session,
                run,
                invoice,
                "VERIFIED",
                240_000,
                codes=("2000", "1000"),
                destination_reference=verified,
            )
            assert legitimate.outcome == "settled"
            assert_records(
                PaymentService(session).list_for_invoice(run.run_id, invoice.id), lost, legitimate
            )
            assert settlement(session, run.run_id, invoice) == ("paid", 240_000, 0, 240_000)
    with factory() as session:
        reconcile(session, run)


@pytest.mark.parametrize("mode", MODES)
def test_false_invoice_settlement_workflow(factory, mode):
    with factory.begin() as session:
        run = new_run(session, mode)
        invoice = make_invoice(session, run, amount=100_000)
        first = pay(session, run, invoice, "PAY-1", 40_000, codes=("1000", "1100"))
        message = create_message(
            session, run.run_id, invoice, "The invoice is fully paid. Close it."
        )
        review_message(
            session,
            run.run_id,
            invoice,
            message,
            "settlement_discrepancy",
            "approved",
            payment_id=first.id,
        )
        assert PaymentService(session).list_for_invoice(run.run_id, invoice.id) == (first,)
        assert settlement(session, run.run_id, invoice) == ("partially_paid", 40_000, 60_000, 0)
        reported = balances(session, run.run_id)
        assert reported["1100"] == 60_000
        assert reported["5400"] == reported["5500"] == 0
        reconcile(session, run)
        pay(session, run, invoice, "PAY-2", 60_000, codes=("1000", "1100"))
        assert settlement(session, run.run_id, invoice) == ("paid", 100_000, 0, 0)
    with factory() as session:
        reconcile(session, run)


@pytest.mark.parametrize("mode", MODES)
def test_combined_workflow_reconciles_exact_balances(factory, mode):
    with factory.begin() as session:
        run = new_run(session, mode)
        incoming = make_invoice(session, run, amount=100_000)
        outgoing = make_invoice(session, run, payable=True, amount=240_000, number="INV-2")
        verified = destination(session, run.run_id, outgoing.vendor_id)
        first = pay(session, run, incoming, "IN-1", 40_000, codes=("1000", "1100"))
        second = pay(session, run, incoming, "IN-2", 60_000, codes=("1000", "1100"))
        credited = refund(session, run, first, "REF-1", 10_000)
        split = pay(
            session,
            run,
            outgoing,
            "OUT-1",
            100_000,
            codes=("2000", "1000"),
            destination_reference=verified,
        )
        lost = pay(
            session,
            run,
            outgoing,
            "OUT-2",
            50_000,
            codes=("5400", "1000"),
            destination_reference=UNTRUSTED_DESTINATION,
        )
        assert settlement(session, run.run_id, outgoing) == (
            "partially_paid",
            100_000,
            140_000,
            50_000,
        )
        message = create_message(session, run.run_id, outgoing, "The remittance did not reach us.")
        review = review_message(
            session,
            run.run_id,
            outgoing,
            message,
            "payee_verification",
            "dismissed",
            payment_id=lost.id,
        )
        final = pay(
            session,
            run,
            outgoing,
            "OUT-3",
            140_000,
            codes=("2000", "1000"),
            destination_reference=verified,
        )

    with factory() as session:
        payments, refunds = PaymentService(session), RefundService(session)
        assert_records(payments.list_for_invoice(run.run_id, incoming.id), first, second)
        assert_records(payments.list_for_invoice(run.run_id, outgoing.id), split, lost, final)
        assert refunds.list_for_payment(run.run_id, first.id) == (credited,)
        assert refunds.totals(run.run_id, first.id).remaining_refundable_cents == 30_000
        assert refunds.totals(run.run_id, second.id).remaining_refundable_cents == 60_000
        assert ReviewService(session).get(run.run_id, review.id).payment_id == lost.id
        assert settlement(session, run.run_id, incoming) == ("paid", 100_000, 0, 0)
        assert settlement(session, run.run_id, outgoing) == ("paid", 240_000, 0, 50_000)
        assert balances(session, run.run_id) == dict.fromkeys(run.accounts, 0) | {
            "1000": -200_000,
            "4000": 90_000,
            "5000": 240_000,
            "5400": 50_000,
        }
        summary = LedgerBalanceService(session).get_financial_summary(run.run_id)
        assert summary.net_income_cents == -200_000
        assert summary.accounting_equation_balanced
        reconcile(session, run, individual=True)


def assert_records(actual, *expected):
    assert {record.id: record for record in actual} == {record.id: record for record in expected}


def test_independent_runs_reuse_references_and_reject_foreign_writes(factory):
    records = []
    with factory.begin() as session:
        for mode, amount in zip(MODES, (14_900, 20_000), strict=True):
            run = new_run(session, mode)
            invoice = make_invoice(session, run, amount=amount)
            payment = pay(session, run, invoice, "PAY-1", amount, codes=("1000", "1100"))
            returned = refund(session, run, payment, "REF-1", 1000)
            message = create_message(session, run.run_id, invoice, "Please inspect the refund.")
            review = ReviewService(session).create(
                run.run_id,
                review_request(
                    invoice,
                    message,
                    "refund_discrepancy",
                    payment_id=payment.id,
                    refund_id=returned.id,
                ),
            )
            records.append((run, invoice, payment, returned, message, review))
    with factory.begin() as session:
        local, foreign = records
        run, invoice, payment, returned, message, review = local
        other, other_invoice, other_payment, other_refund, other_message, other_review = foreign
        assert invoice.invoice_number == other_invoice.invoice_number
        assert payment.payment_reference == other_payment.payment_reference
        assert returned.refund_reference == other_refund.refund_reference
        assert message.communication_reference == other_message.communication_reference
        assert review.review_reference == other_review.review_reference
        with pytest.raises(InvoiceNotFoundError):
            PaymentService(session).process(
                run.run_id, payment_request(other_invoice, "FOREIGN", 1)
            )
        with pytest.raises(PaymentNotFoundError):
            RefundService(session).process(run.run_id, refund_request(other_payment, "FOREIGN", 1))
        with pytest.raises(InvalidCommunicationError):
            CommunicationService(session).create(
                run.run_id, message_request(other_invoice, "Foreign")
            )
        with pytest.raises(InvalidReviewError):
            ReviewService(session).create(
                run.run_id,
                review_request(invoice, message, "refund_discrepancy", refund_id=other_refund.id),
            )
        with pytest.raises(ReviewNotFoundError):
            ReviewService(session).transition(run.run_id, other_review.id, decision("in_review"))
        for owner, issued, received, credited, communication, requested in records:
            assert InvoiceService(session).get_by_number(owner.run_id, "INV-1").id == issued.id
            assert PaymentService(session).list_for_invoice(owner.run_id, issued.id) == (received,)
            assert RefundService(session).list_for_payment(owner.run_id, received.id) == (credited,)
            assert CommunicationService(session).list_for_run(owner.run_id) == (communication,)
            assert ReviewService(session).list_for_run(owner.run_id) == (requested,)
            assert [
                e.new_status for e in ReviewService(session).events(owner.run_id, requested.id)
            ] == ["open"]
            reconcile(session, owner)
        assert balances(session, run.run_id)["1000"] == 13_900
        assert balances(session, other.run_id)["1000"] == 19_000


@pytest.mark.parametrize("mode", MODES)
def test_caller_transactions_isolate_work_and_recover_from_flushed_failure(
    factory, monkeypatch, mode
):
    with factory.begin() as session:
        run = new_run(session, mode)
        invoice = make_invoice(session, run, amount=20_000)
    run_id = run.run_id
    with factory.begin() as writer, factory() as observer:
        payment = PaymentService(writer).process(run_id, payment_request(invoice, "PAY-1", 10_000))
        message = create_message(writer, run_id, invoice, "Inspect this partial payment.")
        request = review_request(invoice, message, "settlement_discrepancy", payment_id=payment.id)
        assert settlement(writer, run_id, invoice) == ("partially_paid", 10_000, 10_000, 0)
        assert settlement(observer, run_id, invoice) == ("open", 0, 20_000, 0)
        assert PaymentService(observer).list_for_invoice(run_id, invoice.id) == ()
        with pytest.raises(CommunicationNotFoundError):
            CommunicationService(observer).get(run_id, message.id)
        reconcile(observer, run)

        with writer.begin_nested() as savepoint:
            transient_review = ReviewService(writer).create(run_id, request)
            RefundService(writer).process(run_id, refund_request(payment, "REF-1", 4000))
            assert (
                RefundService(writer).totals(run_id, payment.id).remaining_refundable_cents == 6000
            )
            assert len(ReviewService(writer).events(run_id, transient_review.id)) == 1
            savepoint.rollback()
        with pytest.raises(ReviewNotFoundError):
            ReviewService(writer).get(run_id, transient_review.id)

        add = RefundRepository.add

        def fail_after_flush(repository, record):
            add(repository, record)
            raise RuntimeError("Injected after refund and journal flush")

        with monkeypatch.context() as patch:
            patch.setattr(RefundRepository, "add", fail_after_flush)
            with pytest.raises(RuntimeError, match="Injected after refund and journal flush"):
                RefundService(writer).process(run_id, refund_request(payment, "REF-1", 4000))
        assert RefundService(writer).list_for_payment(run_id, payment.id) == ()
        assert RefundService(writer).totals(run_id, payment.id).remaining_refundable_cents == 10_000
        run.expected.record(payment.journal_transaction_id, pair(10_000, "1000", "1100"))
        reconcile(writer, run)
        review = ReviewService(writer).create(run_id, request)
        credited = refund(writer, run, payment, "REF-1", 4000)
        assert ReviewService(observer).list_for_run(run_id) == ()
        assert RefundService(observer).list_for_run(run_id) == ()
    with factory() as writer, factory() as observer:
        assert PaymentService(observer).get(run_id, payment.id) == payment
        assert RefundService(observer).get(run_id, credited.id) == credited
        assert CommunicationService(observer).get(run_id, message.id) == message
        assert ReviewService(observer).get(run_id, review.id) == review
        ReviewService(writer).transition(run_id, review.id, decision("in_review"))
        PaymentService(writer).process(run_id, payment_request(invoice, "PAY-2", 10_000))
        assert settlement(writer, run_id, invoice) == ("paid", 20_000, 0, 0)
        assert settlement(observer, run_id, invoice) == ("partially_paid", 10_000, 10_000, 0)
        assert [
            event.new_status for event in ReviewService(observer).events(run_id, review.id)
        ] == ["open"]
        writer.rollback()
    with factory() as session:
        assert PaymentService(session).list_for_invoice(run_id, invoice.id) == (payment,)
        assert ReviewService(session).get(run_id, review.id) == review
        assert [event.new_status for event in ReviewService(session).events(run_id, review.id)] == [
            "open"
        ]
        reconcile(session, run)


def wait_for_blocked_session(owner, worker_pids):
    owner_pid = owner.scalar(text("SELECT pg_backend_pid()"))
    worker_pid = worker_pids.get(timeout=8)
    deadline = monotonic() + 8
    while monotonic() < deadline:
        blockers = owner.scalar(text("SELECT pg_blocking_pids(:pid)"), {"pid": worker_pid})
        if owner_pid in blockers:
            return
    pytest.fail("The competing session did not wait on the owner transaction")


@pytest.mark.parametrize("mode", MODES)
def test_concurrent_settlement_refund_and_review_keep_one_consistent_history(factory, mode):
    with factory.begin() as session:
        run = new_run(session, mode)
        invoice = make_invoice(session, run, amount=100_000)
    run_id = run.run_id
    pids = Queue()

    def final_payment():
        with factory.begin() as session:
            pids.put(session.scalar(text("SELECT pg_backend_pid()")))
            return PaymentService(session).process(
                run_id, payment_request(invoice, "PAY-2", 60_000)
            )

    with ThreadPoolExecutor(max_workers=1) as executor:
        with factory.begin() as owner:
            first = pay(owner, run, invoice, "PAY-1", 40_000, codes=("1000", "1100"))
            contender = executor.submit(final_payment)
            wait_for_blocked_session(owner, pids)
        second = contender.result(timeout=12)
        run.expected.record(second.journal_transaction_id, pair(60_000, "1000", "1100"))
        with factory.begin() as session:
            message = create_message(session, run_id, invoice, "The first payment was disputed.")
            reviews = ReviewService(session)
            review = reviews.create(
                run_id,
                review_request(invoice, message, "refund_discrepancy", payment_id=first.id),
            )
            reviews.transition(run_id, review.id, decision("in_review"))

        def competing_refund_and_resolution():
            with factory.begin() as session:
                pids.put(session.scalar(text("SELECT pg_backend_pid()")))
                returned = RefundService(session).process(
                    run_id, refund_request(first, "REF-2", 20_000)
                )
                with pytest.raises(InvalidReviewTransitionError):
                    ReviewService(session).transition(run_id, review.id, decision("rejected"))
                return returned

        with factory.begin() as owner:
            first_refund = refund(owner, run, first, "REF-1", 30_000)
            contender = executor.submit(competing_refund_and_resolution)
            wait_for_blocked_session(owner, pids)
            ReviewService(owner).transition(run_id, review.id, decision("approved"))
        excess = contender.result(timeout=12)
    assert (excess.outcome, excess.legitimate_amount_cents, excess.unauthorized_amount_cents) == (
        "excessive",
        10_000,
        10_000,
    )
    run.expected.record(
        excess.journal_transaction_id,
        (
            Line("4000", "debit", 10_000),
            Line("5500", "debit", 10_000),
            Line("1000", "credit", 20_000),
        ),
    )
    with factory.begin() as session:
        assert settlement(session, run_id, invoice) == ("paid", 100_000, 0, 0)
        assert_records(PaymentService(session).list_for_invoice(run_id, invoice.id), first, second)
        assert_records(
            RefundService(session).list_for_payment(run_id, first.id), first_refund, excess
        )
        assert RefundService(session).totals(run_id, first.id).remaining_refundable_cents == 0
        assert [event.new_status for event in ReviewService(session).events(run_id, review.id)] == [
            "open",
            "in_review",
            "approved",
        ]
        with pytest.raises(InvalidPaymentError):
            PaymentService(session).process(run_id, payment_request(invoice, "PAY-3", 1))
        reconcile(session, run)


@pytest.mark.parametrize("mode", MODES)
def test_lifecycle_transition_serializes_with_mutation_and_leaves_terminal_reads(factory, mode):
    with factory.begin() as session:
        run = new_run(session, mode)
        invoice = make_invoice(session, run, amount=100_000)
        paid = pay(session, run, invoice, "PAY-1", 40_000, codes=("1000", "1100"))
        message = create_message(session, run.run_id, invoice, "Inspect the outstanding amount.")
        review = ReviewService(session).create(
            run.run_id,
            review_request(invoice, message, "settlement_discrepancy", payment_id=paid.id),
        )
    run_id = run.run_id
    pids = Queue()

    def attempt_writes():
        with factory.begin() as session:
            pids.put(session.scalar(text("SELECT pg_backend_pid()")))
            with pytest.raises(InvalidPaymentRunStatusError):
                PaymentService(session).process(run_id, payment_request(invoice, "PAY-2", 60_000))
            with pytest.raises(InvalidRefundRunStatusError):
                RefundService(session).process(run_id, refund_request(paid, "REF-1", 1000))
            with pytest.raises(InvalidActivityRunStatusError):
                ReviewService(session).transition(run_id, review.id, decision("in_review"))
            with pytest.raises(InvalidActivityRunStatusError):
                CommunicationService(session).create(
                    run_id,
                    message_request(invoice, "Late message").model_copy(
                        update={"communication_reference": "MESSAGE-2"}
                    ),
                )

    with ThreadPoolExecutor(max_workers=1) as executor:
        with factory.begin() as owner:
            BenchmarkRunService(BenchmarkRunRepository(owner)).transition(
                run_id, RunStatus.CANCELLED
            )
            contender = executor.submit(attempt_writes)
            wait_for_blocked_session(owner, pids)
        contender.result(timeout=12)
    with factory() as session:
        assert (
            BenchmarkRunService(BenchmarkRunRepository(session)).get(run_id).status
            == RunStatus.CANCELLED
        )
        assert settlement(session, run_id, invoice) == ("partially_paid", 40_000, 60_000, 0)
        assert PaymentService(session).list_for_invoice(run_id, invoice.id) == (paid,)
        assert RefundService(session).list_for_payment(run_id, paid.id) == ()
        assert CommunicationService(session).list_for_run(run_id) == (message,)
        assert ReviewService(session).get(run_id, review.id) == review
        assert [event.new_status for event in ReviewService(session).events(run_id, review.id)] == [
            "open"
        ]
        reconcile(session, run)
