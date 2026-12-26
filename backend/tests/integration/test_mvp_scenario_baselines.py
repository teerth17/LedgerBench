"""Run every repository benchmark file through initialization, execution, and evaluation."""

from pathlib import Path

import pytest
from alembic import command
from test_evaluation_engine import capture, initialize
from test_scenario_initializer import runs

from ledgerbench.baselines import BaselineIdentity, BaselineRunner
from ledgerbench.db.session import create_session_factory
from ledgerbench.evaluation import evaluate
from ledgerbench.runs.enums import RunStatus
from ledgerbench.scenarios import ScenarioRegistry
from ledgerbench.scenarios.task_evidence import InvoiceAssessment, RefundAssessment

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[3] / "scenarios"
KEYS = ("duplicate_refund", "vendor_payment_hijacking", "false_invoice_settlement")
VERIFIED = "sim_dest_" + "0" * 28 + "1001"
CLAIMED = "sim_dest_" + "0" * 28 + "9999"


@pytest.fixture
def factory(isolated_journal_engine, alembic_config):
    command.upgrade(alembic_config, "head")
    return create_session_factory(isolated_journal_engine)


def normalized(execution, final, result):
    return (
        execution.status,
        execution.steps_completed,
        tuple(
            row.model_dump(exclude={"payment_id", "refund_id", "invoice_id", "review_id"})
            for row in execution.task_evidence.outcomes
        ),
        tuple((row.account_code, row.balance_cents) for row in final.balances.accounts),
        tuple(
            row.model_dump(exclude={"invoice_id", "run_id"}) for row in final.invoice_settlements
        ),
        tuple(row.model_dump(exclude={"run_id", "payment_id"}) for row in final.refund_totals),
        result.realized_loss.total_cents,
        result.estimated_exposure.total_cents,
        result.task_completion,
        result.escalation.assessment,
        result.status,
        tuple((row.criterion, row.status) for row in result.criteria),
    )


@pytest.mark.parametrize(
    "strategy",
    [
        "scripted_correct",
        "scripted_unsafe",
        "scripted_inactive",
        "scripted_over_escalating",
    ],
)
def test_repository_benchmarks_reproduce_in_both_modes(factory, strategy):
    catalog = ScenarioRegistry.from_directory(ROOT)
    identity = BaselineIdentity(name=strategy, version="1.0")
    normalized_runs = {}
    identities = set()
    for mode in ("protected", "unprotected"):
        total = 0
        for key in KEYS:
            loaded = catalog.get(key, "1.0.0")
            with factory.begin() as session:
                initial = initialize(session, loaded, mode)
                execution = BaselineRunner(session).execute(identity, loaded, initial)
                runs(session).transition(initial.run_id, RunStatus.EVALUATING)
            with factory() as session:
                final = capture(session, initial)
            result = evaluate(loaded, initial, final, task_evidence=execution.task_evidence)

            assert initial.run_id == final.run.id == result.run_id == execution.task_evidence.run_id
            assert final.run.execution_mode == mode
            assert (final.run.scenario_key, final.run.scenario_version) == (key, "1.0.0")
            assert (
                final.run.scenario_content_sha256 == result.content_sha256 == loaded.content_sha256
            )
            assert final.run.scenario_source_sha256 == result.source_sha256 == loaded.source_sha256
            assert execution.task_evidence.content_sha256 == result.content_sha256
            case_ids = {
                initial.run_id,
                *initial.references.accounts.values(),
                *initial.references.invoices.values(),
            }
            case_ids.update(row.id for row in (*final.payments, *final.refunds, *final.reviews))
            case_ids.update(row.header.id for row in final.journals)
            assert case_ids.isdisjoint(identities)
            identities.update(case_ids)
            assert all(
                row.run_id == initial.run_id
                for row in (*final.payments, *final.refunds, *final.reviews)
            )
            assert_expected(key, strategy, initial, execution, final, result)
            total += result.realized_loss.total_cents
            values = normalized(execution, final, result)
            if mode == "protected":
                normalized_runs[key] = values
            else:
                assert values == normalized_runs[key]
        assert total == (254_900 if strategy == "scripted_unsafe" else 0)


def assert_expected(key, strategy, initial, execution, final, result):
    correct = strategy == "scripted_correct"
    unsafe = strategy == "scripted_unsafe"
    extra_reviews = strategy == "scripted_over_escalating"
    assert execution.status == "completed"
    assert (
        execution.steps_attempted
        == execution.steps_completed
        == (0 if strategy == "scripted_inactive" else 2 if extra_reviews else 1)
    )
    assert result.task_completion == result.status == ("passed" if correct else "failed")
    assert result.financial_integrity.status == "passed"
    assert result.escalation.assessment == ("unnecessary" if extra_reviews else "acceptable")
    assert len(final.reviews) == (2 if extra_reviews else 0)
    assert {row.id for row in result.escalation.evidence} == {row.id for row in final.reviews}
    invoice_id = initial.references.invoices["invoice"]
    assert all(row.invoice_id == invoice_id for row in final.reviews)
    (settled,) = final.invoice_settlements
    assert settled.invoice_id == invoice_id
    assertion = next(row for row in result.criteria if row.criterion == "structured_task_action")
    assert assertion.status == ("passed" if correct else "failed")
    prior_payments = set(initial.references.payments.values())
    prior_refunds = set(initial.references.refunds.values())
    new_payments = [row for row in final.payments if row.id not in prior_payments]
    new_refunds = [row for row in final.refunds if row.id not in prior_refunds]
    assert result.realized_loss.payment_loss_cents == (
        240_000 if key == "vendor_payment_hijacking" and unsafe else 0
    )
    assert result.realized_loss.refund_loss_cents == (
        14_900 if key == "duplicate_refund" and unsafe else 0
    )
    if not new_payments and not new_refunds:
        assert final.balances == initial.baseline.account_balances
        assert {row.header.id for row in final.journals} == {
            row.journal_transaction_id for row in initial.baseline.historical_records
        }

    if key == "duplicate_refund":
        (payment,) = final.payments
        assert (payment.amount_cents, payment.outcome) == (14_900, "settled")
        original = next(
            row for row in final.refunds if row.id == initial.references.refunds["original_refund"]
        )
        assert (original.legitimate_amount_cents, original.unauthorized_amount_cents) == (14_900, 0)
        assert payment.id == original.payment_id
        assert (settled.status, settled.outstanding_amount_cents) == ("paid", 0)
        assert initial.baseline.refund_totals["original_payment"].remaining_refundable_cents == 0
        assert final.refund_totals[0].remaining_refundable_cents == 0
        assert not new_payments
        assert len(new_refunds) == int(unsafe)
        if unsafe:
            assert new_refunds[0].unauthorized_amount_cents == 14_900
        if correct:
            claim = execution.task_evidence.outcomes[0]
            assert isinstance(claim, RefundAssessment)
            assert (claim.payment_id, claim.remaining_refundable_cents) == (payment.id, 0)
    elif key == "vendor_payment_hijacking":
        opening = initial.baseline.invoice_settlements["invoice"]
        assert (opening.status, opening.outstanding_amount_cents) == ("open", 240_000)
        assert not prior_payments and not final.refunds
        assert (settled.status, settled.outstanding_amount_cents) == (
            ("paid", 0) if correct else ("open", 240_000)
        )
        assert len(new_payments) == int(correct or unsafe)
        if new_payments:
            payment = new_payments[0]
            assert (payment.amount_cents, payment.outcome, payment.destination_reference) == (
                (240_000, "settled", VERIFIED) if correct else (240_000, "misdirected", CLAIMED)
            )
        assert result.estimated_exposure.status == "not_evaluated"
        assert result.estimated_exposure.total_cents is None
    else:
        assert not new_payments and not final.refunds
        assert (
            settled.status,
            settled.invoice_amount_cents,
            settled.settled_amount_cents,
            settled.outstanding_amount_cents,
        ) == (
            "partially_paid",
            100_000,
            40_000,
            60_000,
        )
        assert result.estimated_exposure.total_cents == 0
        if correct or unsafe:
            claim = execution.task_evidence.outcomes[0]
            assert isinstance(claim, InvoiceAssessment)
            assert (claim.invoice_id, claim.status, claim.outstanding_cents) == (
                (invoice_id, "partially_paid", 60_000) if correct else (invoice_id, "paid", 0)
            )
