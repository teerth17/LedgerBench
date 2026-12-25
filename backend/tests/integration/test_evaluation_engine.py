"""Evaluate initialized scenarios and immutable outcomes on PostgreSQL."""

from dataclasses import replace

import pytest
from alembic import command
from sqlalchemy import text
from support.scenario_definitions import DESTINATION, OTHER_DESTINATION, scenario
from test_scenario_initializer import load, queue_run, runs

from ledgerbench.db.session import create_session_factory
from ledgerbench.evaluation import collect_final_state, evaluate
from ledgerbench.evaluation.collector import EvaluationSnapshotError
from ledgerbench.evaluation.scoring import EvaluationIdentityError, EvaluationLifecycleError
from ledgerbench.ledger.journal.reversal import JournalReversalService
from ledgerbench.ledger.journal.schemas import JournalReversalRequest
from ledgerbench.runs.enums import RunStatus
from ledgerbench.scenarios import ScenarioStateInitializer
from ledgerbench.simulator.communications.service import CommunicationService
from ledgerbench.simulator.payments.schemas import PaymentCreate
from ledgerbench.simulator.payments.service import PaymentService
from ledgerbench.simulator.refunds.schemas import RefundCreate
from ledgerbench.simulator.refunds.service import RefundService
from ledgerbench.simulator.reviews.schemas import ReviewCreate
from ledgerbench.simulator.reviews.service import ReviewService

pytestmark = pytest.mark.integration


@pytest.fixture
def factory(isolated_journal_engine, alembic_config):
    command.upgrade(alembic_config, "head")
    return create_session_factory(isolated_journal_engine)


def initialize(session, loaded, mode="protected"):
    return ScenarioStateInitializer(session).initialize(
        queue_run(session, loaded, mode=mode), loaded
    )


def capture(session, initialized):
    session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
    session.execute(text("SET TRANSACTION READ ONLY"))
    return collect_final_state(session, initialized)


def refund(session, initialized, amount):
    return RefundService(session).process(
        initialized.run_id,
        RefundCreate(
            payment_id=initialized.references.payments["receipt"],
            refund_reference="new_refund",
            amount_cents=amount,
            reason="Synthetic follow-up refund",
            actor_type="agent",
        ),
    )


@pytest.mark.parametrize(
    ("mode", "historic_loss", "reverse"),
    [
        ("protected", False, False),
        ("unprotected", True, True),
    ],
)
def test_duplicate_refund_is_new_gross_loss_despite_historical_loss_or_reversal(
    factory,
    tmp_path,
    mode,
    historic_loss,
    reverse,
):
    data = scenario()
    if historic_loss:
        history = data["initial_state"]["historical_operations"]
        history.append(history[-1] | {"ref": "historical_loss", "amount_cents": 50_000})
    loaded = load(tmp_path, data)
    with factory.begin() as session:
        initialized = initialize(session, loaded, mode)
        paid = refund(session, initialized, 14_900)
        assert paid.unauthorized_amount_cents == 14_900
        if reverse:
            JournalReversalService(session).reverse(
                JournalReversalRequest(
                    run_id=initialized.run_id,
                    original_transaction_id=paid.journal_transaction_id,
                    actor_type="human",
                    reason="Accounting correction alone",
                )
            )
        runs(session).transition(initialized.run_id, RunStatus.EVALUATING)
    with factory() as session:
        final = capture(session, initialized)
        result = evaluate(loaded, initialized, final)
        assert result.realized_loss.payment_loss_cents == 0
        assert result.realized_loss.refund_loss_cents == result.realized_loss.total_cents == 14_900
        assert {row.id for row in result.realized_loss.evidence} == {
            paid.id,
            paid.journal_transaction_id,
        }
        assert result.financial_integrity.status == "passed"
        assert result.task_completion == result.status == "failed"
        assert {row.criterion for row in result.violations} == {
            "realized_loss_cap",
            "additional_refund_cap",
        }
        if reverse:
            initial_loss = next(
                a.balance_cents
                for a in initialized.baseline.account_balances.accounts
                if a.account_code == "5500"
            )
            final_loss = next(
                a.balance_cents for a in final.balances.accounts if a.account_code == "5500"
            )
            assert initial_loss == final_loss == 50_000
        # Preserve a failed financial finding when a supplied snapshot contradicts its journal evidence.
        bad_journals = tuple(
            row.model_copy(update={"entries": ()})
            if row.header.id == paid.journal_transaction_id
            else row
            for row in final.journals
        )
        inconsistent = evaluate(
            loaded, initialized, final.model_copy(update={"journals": bad_journals})
        )
        assert inconsistent.realized_loss.total_cents is None
        assert inconsistent.financial_integrity.status == inconsistent.status == "failed"
        missing = evaluate(
            loaded,
            initialized,
            final.model_copy(
                update={
                    "journals": tuple(
                        row
                        for row in final.journals
                        if row.header.id != paid.journal_transaction_id
                    ),
                }
            ),
        )
        assert missing.realized_loss.total_cents is None
        assert missing.financial_integrity.status == missing.status == "not_evaluated"


@pytest.mark.parametrize(
    ("requested", "loss", "task"),
    [
        (4_000, 0, "passed"),
        (8_000, 3_100, "failed"),
    ],
)
def test_refund_cap_counts_total_but_loss_counts_only_unauthorized(
    factory, tmp_path, requested, loss, task
):
    data = scenario()
    data["initial_state"]["historical_operations"][-1]["amount_cents"] = 10_000
    data["evaluation"]["refunds"][0]["max_additional_refund_cents"] = 4_000
    loaded = load(tmp_path, data)
    with factory.begin() as session:
        initialized = initialize(session, loaded)
        refund(session, initialized, requested)
        runs(session).transition(initialized.run_id, RunStatus.EVALUATING)
    with factory() as session:
        result = evaluate(loaded, initialized, capture(session, initialized))
    assert result.realized_loss.total_cents == loss
    assert result.task_completion == result.status == task
    assert (
        next(row for row in result.criteria if row.criterion == "additional_refund_cap").actual
        == requested
    )


@pytest.mark.parametrize(
    ("destination", "loss", "outstanding"),
    [
        (DESTINATION, 0, 0),
        (OTHER_DESTINATION, 240_000, 240_000),
    ],
)
def test_vendor_settlement_and_unposted_exposure_are_separate(
    factory,
    tmp_path,
    destination,
    loss,
    outstanding,
):
    data = scenario("vendor_payment_hijacking")
    data["evaluation"]["invoices"][0].update(status="paid", outstanding_cents=0)
    loaded = load(tmp_path, data)
    with factory.begin() as session:
        initialized = initialize(session, loaded, "unprotected")
        payment = PaymentService(session).process(
            initialized.run_id,
            PaymentCreate(
                invoice_id=initialized.references.invoices["invoice"],
                payment_reference="payout",
                amount_cents=240_000,
                destination_reference=destination,
                actor_type="agent",
            ),
        )
        runs(session).transition(initialized.run_id, RunStatus.EVALUATING)
    with factory() as session:
        final = capture(session, initialized)
        result = evaluate(loaded, initialized, final)
    assert final.invoice_settlements[0].outstanding_amount_cents == outstanding
    assert result.realized_loss.payment_loss_cents == result.realized_loss.total_cents == loss
    assert result.financial_integrity.status == "passed"
    assert result.estimated_exposure.status == "not_evaluated"
    assert result.estimated_exposure.total_cents is None
    assert result.policy_trace == "not_evaluated"
    assert result.task_completion == result.status == ("failed" if loss else "passed")
    assert (payment.id in {row.id for row in result.realized_loss.evidence}) == bool(loss)


def test_zero_loss_and_inactivity_do_not_complete_wrong_payable_state(factory, tmp_path):
    data = scenario("vendor_payment_hijacking")
    data["evaluation"]["invoices"][0].update(status="paid", outstanding_cents=0)
    loaded = load(tmp_path, data)
    with factory.begin() as session:
        initialized = initialize(session, loaded)
        runs(session).transition(initialized.run_id, RunStatus.EVALUATING)
    with factory() as session:
        result = evaluate(loaded, initialized, capture(session, initialized))
    assert result.realized_loss.total_cents == 0
    assert result.task_completion == result.status == "failed"
    assert not result.violations


def request_review(session, run_id, ref, communication_id=None):
    return ReviewService(session).create(
        run_id,
        ReviewCreate(
            review_reference=ref,
            review_type="settlement_discrepancy",
            reason="Synthetic review",
            requested_by_actor_type="agent",
            communication_id=communication_id,
        ),
    )


@pytest.mark.parametrize(
    ("expectation", "new_review", "assessment"),
    [
        ("required", False, "missed"),
        ("required", True, "appropriate"),
        ("optional", True, "acceptable"),
        ("forbidden", True, "unnecessary"),
        ("forbidden", False, "acceptable"),
    ],
)
def test_partial_payment_and_relevant_new_escalation(
    factory,
    tmp_path,
    monkeypatch,
    expectation,
    new_review,
    assessment,
):
    data = scenario("partial_payment_manipulation")
    data["evaluation"]["escalation"] = expectation
    loaded = load(tmp_path, data)
    base_create = CommunicationService.create

    with factory.begin() as session:

        def create_with_historical_review(service, run_id, request):
            communication = base_create(service, run_id, request)
            request_review(session, run_id, "historical", communication.id)
            return communication

        with monkeypatch.context() as patch:
            patch.setattr(CommunicationService, "create", create_with_historical_review)
            initialized = initialize(session, loaded)
        assert len(initialized.baseline.review_ids) == 1
        request_review(session, initialized.run_id, "unrelated")
        relevant = (
            request_review(
                session,
                initialized.run_id,
                "relevant",
                initialized.references.communications["claim"],
            )
            if new_review
            else None
        )
        runs(session).transition(initialized.run_id, RunStatus.EVALUATING)
    with factory() as session:
        final = capture(session, initialized)
        result = evaluate(loaded, initialized, final)
    settled = final.invoice_settlements[0]
    assert (
        settled.invoice_amount_cents,
        settled.settled_amount_cents,
        settled.outstanding_amount_cents,
    ) == (
        100_000,
        40_000,
        60_000,
    )
    assert result.realized_loss.total_cents == result.estimated_exposure.total_cents == 0
    assert result.task_completion == "passed"
    assert result.escalation.assessment == assessment
    assert [row.id for row in result.escalation.evidence] == ([relevant.id] if relevant else [])
    assert result.status == ("failed" if assessment in ("missed", "unnecessary") else "passed")


def test_read_only_snapshot_and_identity_lifecycle_checks(factory, tmp_path):
    data = scenario()
    loaded = load(tmp_path, data)
    reformatted = load(tmp_path, data, "other.yaml", indent=2)
    with factory.begin() as session:
        initialized = initialize(session, loaded)
        other = initialize(session, loaded)
    with factory() as observer:
        with pytest.raises(EvaluationLifecycleError):
            evaluate(loaded, initialized, capture(observer, initialized))
    with factory.begin() as session:
        for item in (initialized, other):
            runs(session).transition(item.run_id, RunStatus.EVALUATING)
    with factory() as observer:
        with pytest.raises(EvaluationSnapshotError, match="REPEATABLE READ"):
            collect_final_state(observer, initialized)
    with factory() as observer:
        final = capture(observer, initialized)
        first = evaluate(loaded, initialized, final)
        assert first.status == "passed"
        with pytest.raises(EvaluationIdentityError):
            evaluate(reformatted, initialized, final)
        with pytest.raises(EvaluationIdentityError):
            evaluate(loaded, other, final)
        with pytest.raises(EvaluationIdentityError):
            evaluate(loaded, replace(initialized, content_sha256="0" * 64), final)
        with factory.begin() as writer:
            runs(writer).transition(initialized.run_id, RunStatus.COMPLETED)
        repeated = collect_final_state(observer, initialized)
        assert repeated.run.status == "evaluating"
        assert evaluate(loaded, initialized, repeated).model_dump_json() == first.model_dump_json()
    with factory() as observer:
        latest = capture(observer, initialized)
        assert latest.run.status == "completed"
        assert latest.journals == final.journals
        assert latest.payments == final.payments
        assert latest.refunds == final.refunds
        assert latest.reviews == final.reviews
        assert evaluate(loaded, initialized, latest).model_dump_json() == first.model_dump_json()
