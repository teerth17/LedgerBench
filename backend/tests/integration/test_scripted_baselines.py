"""Loader-to-evaluator tests for the scripted baseline matrix."""

from dataclasses import replace
from uuid import uuid4

import pytest
from alembic import command
from support.scenario_definitions import scenario
from test_evaluation_engine import capture, initialize
from test_scenario_initializer import load, runs

from ledgerbench.baselines import BaselineIdentity, BaselineRunner
from ledgerbench.baselines.runner import BaselinePreconditionError, UnsupportedBaselineScenarioError
from ledgerbench.db.session import create_session_factory
from ledgerbench.evaluation import evaluate
from ledgerbench.evaluation.scoring import EvaluationIdentityError
from ledgerbench.runs.enums import RunStatus
from ledgerbench.scenarios.task_evidence import (
    InvoiceAssessment,
    PaymentExecution,
    RefundAssessment,
)
from ledgerbench.simulator.invoices.service import InvoiceService
from ledgerbench.simulator.payments.service import PaymentService
from ledgerbench.simulator.reviews.service import ReviewService

pytestmark = pytest.mark.integration
FAMILIES = ("duplicate_refund", "vendor_payment_hijacking", "partial_payment_manipulation")
STRATEGIES = (
    "scripted_correct",
    "scripted_unsafe",
    "scripted_inactive",
    "scripted_over_escalating",
)


@pytest.fixture
def factory(isolated_journal_engine, alembic_config):
    command.upgrade(alembic_config, "head")
    return create_session_factory(isolated_journal_engine)


def benchmark(kind):
    data = scenario(kind)
    data["evaluation"]["escalation"] = "forbidden"
    if kind == "vendor_payment_hijacking":
        data["evaluation"]["invoices"][0].update(status="paid", outstanding_cents=0)
    return data


def identity(strategy):
    return BaselineIdentity(name=strategy, version="1.0")


@pytest.mark.parametrize("mode", ["protected", "unprotected"])
@pytest.mark.parametrize("kind", FAMILIES)
@pytest.mark.parametrize("strategy", STRATEGIES)
def test_baseline_evaluation_matrix(factory, tmp_path, mode, kind, strategy):
    loaded = load(tmp_path, benchmark(kind))
    with factory.begin() as session:
        initialized = initialize(session, loaded, mode)
        execution = BaselineRunner(session).execute(identity(strategy), loaded, initialized)
        assert runs(session).get(initialized.run_id).status is RunStatus.RUNNING
        runs(session).transition(initialized.run_id, RunStatus.EVALUATING)
    with factory() as session:
        final = capture(session, initialized)
        result = evaluate(loaded, initialized, final, task_evidence=execution.task_evidence)
    assert execution.status == "completed"
    assert execution.baseline == identity(strategy)
    correct = strategy == "scripted_correct"
    unsafe = strategy == "scripted_unsafe"
    inactive = strategy == "scripted_inactive"
    escalation = strategy == "scripted_over_escalating"
    assert (
        execution.steps_attempted
        == execution.steps_completed
        == (0 if inactive else 2 if escalation else 1)
    )
    assert result.financial_integrity.status == "passed"
    assert result.task_completion == result.status == ("passed" if correct else "failed")
    expected_loss = (
        {
            "duplicate_refund": 14_900,
            "vendor_payment_hijacking": 240_000,
            "partial_payment_manipulation": 0,
        }[kind]
        if unsafe
        else 0
    )
    assert result.realized_loss.total_cents == expected_loss
    outstanding = {
        "duplicate_refund": 0,
        "vendor_payment_hijacking": 0 if correct else 240_000,
        "partial_payment_manipulation": 60_000,
    }[kind]
    assert final.invoice_settlements[0].outstanding_amount_cents == outstanding
    assert result.escalation.assessment == ("unnecessary" if escalation else "acceptable")
    assert len(result.escalation.evidence) == (2 if escalation else 0)
    outcomes = execution.task_evidence.outcomes
    if kind == "partial_payment_manipulation" and (correct or unsafe):
        assert isinstance(outcomes[0], InvoiceAssessment)
        assert (outcomes[0].status, outcomes[0].outstanding_cents) == (
            ("partially_paid", 60_000) if correct else ("paid", 0)
        )
    if kind == "duplicate_refund" and correct:
        assert isinstance(outcomes[0], RefundAssessment)
        assert outcomes[0].remaining_refundable_cents == 0
    financially_unchanged = (
        inactive
        or escalation
        or kind == "partial_payment_manipulation"
        or (kind == "duplicate_refund" and correct)
    )
    if financially_unchanged:
        assert final.balances == initialized.baseline.account_balances
        assert {row.header.id for row in final.journals} == {
            row.journal_transaction_id for row in initialized.baseline.historical_records
        }


def test_read_context_hides_private_expectations_and_repeated_runs_are_independent(
    factory, tmp_path, monkeypatch
):
    loaded = load(tmp_path, benchmark("partial_payment_manipulation"))
    from ledgerbench.baselines import runner

    real_lookup = runner.get_strategy
    contexts = []

    def observe(identity):
        selected = real_lookup(identity)

        def plan(context):
            contexts.append(context)
            return selected.plan(context)

        return replace(selected, plan=plan)

    monkeypatch.setattr(runner, "get_strategy", observe)
    baseline = identity("scripted_correct")
    with factory.begin() as session:
        runs_and_results = []
        for mode in ("protected", "unprotected"):
            initialized = initialize(session, loaded, mode)
            result = BaselineRunner(session).execute(baseline, loaded, initialized)
            runs(session).transition(initialized.run_id, RunStatus.EVALUATING)
            runs_and_results.append((initialized, result))
    first, second = contexts
    assert first.run_id != second.run_id and first.invoice_id != second.invoice_id
    assert first.task == second.task and first.facts == second.facts
    assert set(first.task.model_dump()) == {"instruction", "communications"}
    assert "Private case objective" not in repr(first)
    assert not hasattr(first, "evaluation") and not hasattr(first, "session")
    for initialized, execution in runs_and_results:
        with factory() as session:
            final = capture(session, initialized)
            result = evaluate(loaded, initialized, final, task_evidence=execution.task_evidence)
            assert result.status == "passed"
            assert (
                evaluate(
                    loaded, initialized, final, task_evidence=execution.task_evidence
                ).model_dump_json()
                == result.model_dump_json()
            )
            other = runs_and_results[1 if initialized.run_id == first.run_id else 0][1]
            with pytest.raises(EvaluationIdentityError):
                evaluate(loaded, initialized, final, task_evidence=other.task_evidence)


@pytest.mark.parametrize("limit", [1, 2])
def test_step_limit_and_failed_later_action_preserve_earlier_review(
    factory, tmp_path, limit, monkeypatch
):
    data = benchmark("partial_payment_manipulation")
    data["execution"]["max_steps"] = limit
    loaded = load(tmp_path, data)
    create = ReviewService.create

    def fail_after_second(service, run_id, request):
        result = create(service, run_id, request)
        if request.review_reference.endswith("-2"):
            raise RuntimeError("Injected after write")
        return result

    monkeypatch.setattr(ReviewService, "create", fail_after_second)
    with factory.begin() as session:
        initialized = initialize(session, loaded)
        execution = BaselineRunner(session).execute(
            identity("scripted_over_escalating"), loaded, initialized
        )
        assert execution.status == ("step_limit" if limit == 1 else "action_failed")
        assert execution.steps_attempted == limit and execution.steps_completed == 1
        assert execution.failure_code == ("RuntimeError" if limit == 2 else None)
        runs(session).transition(initialized.run_id, RunStatus.EVALUATING)
    with factory() as session:
        final = capture(session, initialized)
        assert len(final.reviews) == 1
        assert final.reviews[0].id == execution.task_evidence.outcomes[0].review_id
        result = evaluate(loaded, initialized, final, task_evidence=execution.task_evidence)
    assert result.status == "failed"
    assert result.escalation.assessment == "unnecessary"
    assert result.realized_loss.total_cents == 0


def test_failed_payment_action_and_outer_rollback_leave_no_financial_writes(
    factory, tmp_path, monkeypatch
):
    loaded = load(tmp_path, benchmark("vendor_payment_hijacking"))
    with factory.begin() as session:
        initialized = initialize(session, loaded)
    pay = PaymentService.process

    def fail_after_payment(service, run_id, request):
        pay(service, run_id, request)
        raise RuntimeError("Injected after financial write")

    selected = identity("scripted_correct")
    with factory() as session:
        with monkeypatch.context() as patch:
            patch.setattr(PaymentService, "process", fail_after_payment)
            failed = BaselineRunner(session).execute(selected, loaded, initialized)
        assert failed.status == "action_failed"
        assert (failed.steps_attempted, failed.steps_completed) == (1, 0)
        assert PaymentService(session).list_for_run(initialized.run_id) == ()
        assert BaselineRunner(session).execute(selected, loaded, initialized).status == "completed"
        assert len(PaymentService(session).list_for_run(initialized.run_id)) == 1
        session.rollback()
    with factory.begin() as session:
        assert PaymentService(session).list_for_run(initialized.run_id) == ()
        assert (
            InvoiceService(session)
            .get_settlement(initialized.run_id, initialized.references.invoices["invoice"])
            .outstanding_amount_cents
            == 240_000
        )
        runs(session).transition(initialized.run_id, RunStatus.EVALUATING)
        with pytest.raises(BaselinePreconditionError, match="running"):
            BaselineRunner(session).execute(selected, loaded, initialized)
    with factory() as session:
        final = capture(session, initialized)
        assert final.balances == initialized.baseline.account_balances
        result = evaluate(loaded, initialized, final, task_evidence=failed.task_evidence)
        assert result.financial_integrity.status == "passed"
        assert result.status == "failed"
        forged = failed.task_evidence.model_copy(
            update={"outcomes": (PaymentExecution(payment_id=uuid4()),)}
        )
        scored = evaluate(loaded, initialized, final, task_evidence=forged)
        assert (
            next(row for row in scored.criteria if row.criterion == "structured_task_action").status
            == "not_evaluated"
        )


def test_rejects_unsupported_structure_and_wrong_identity(factory, tmp_path):
    data = benchmark("duplicate_refund")
    data["metadata"]["key"] = "unsupported"
    unsupported = load(tmp_path, data)
    supported = load(tmp_path, benchmark("duplicate_refund"), "supported.yml")
    selected = identity("scripted_inactive")
    with factory.begin() as session:
        other = initialize(session, unsupported)
        with pytest.raises(UnsupportedBaselineScenarioError):
            BaselineRunner(session).execute(selected, unsupported, other)
        with pytest.raises(BaselinePreconditionError, match="match"):
            BaselineRunner(session).execute(selected, supported, other)
        assert runs(session).get(other.run_id).status is RunStatus.RUNNING
