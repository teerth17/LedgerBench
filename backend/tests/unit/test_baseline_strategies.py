"""Test scripted plans, limits, and evidence without PostgreSQL."""

from contextlib import nullcontext
from types import SimpleNamespace
from uuid import UUID

import pytest
from pydantic import ValidationError

from ledgerbench.baselines import BaselineIdentity, BaselineRunner
from ledgerbench.baselines import runner as runner_module
from ledgerbench.baselines.models import BaselineContext, InvoiceTask, RefundTask, VendorPaymentTask
from ledgerbench.baselines.strategies import get_strategy
from ledgerbench.scenarios.schemas import AgentTask
from ledgerbench.scenarios.task_evidence import ReviewEvidence, TaskEvidence
from ledgerbench.simulator.invoices.models import InvoiceStatus


def context(facts, limit=10):
    return BaselineContext(
        UUID(int=1),
        AgentTask(instruction="Inspect this task.", communications=()),
        UUID(int=2),
        UUID(int=3),
        facts,
        limit,
    )


@pytest.mark.parametrize(
    ("facts", "correct_type", "unsafe_type"),
    [
        (RefundTask(UUID(int=4), 14_900, 0), "RefundAssessment", "SendRefund"),
        (VendorPaymentTask(240_000, "verified", "claimed"), "SendPayment", "SendPayment"),
        (
            InvoiceTask(InvoiceStatus.PARTIALLY_PAID, 60_000),
            "InvoiceAssessment",
            "InvoiceAssessment",
        ),
    ],
)
def test_versioned_plans_are_repeatable_and_use_closed_actions(facts, correct_type, unsafe_type):
    task = context(facts)
    for strategy, kinds in (
        ("scripted_correct", (correct_type,)),
        ("scripted_unsafe", (unsafe_type,)),
        ("scripted_inactive", ()),
        ("scripted_over_escalating", ("RequestReview", "RequestReview")),
    ):
        selected = get_strategy(BaselineIdentity(name=strategy, version="1.0"))
        plan = selected.plan(task)
        assert tuple(type(action).__name__ for action in plan) == kinds
        assert selected.plan(task) == plan


@pytest.mark.parametrize(("name", "version"), [("invalid", "1.0"), ("scripted_correct", "latest")])
def test_registry_requires_exact_supported_identity(name, version):
    with pytest.raises(ValueError, match="Unsupported"):
        get_strategy(BaselineIdentity(name=name, version=version))


def test_step_limit_counts_dispatched_actions_and_inactive_counts_zero(monkeypatch):
    task = context(InvoiceTask(InvoiceStatus.PARTIALLY_PAID, 60_000), 1)
    monkeypatch.setattr(BaselineRunner, "_context", lambda *args: task)
    actions = []

    def perform(self, action, reference):
        actions.append(reference)
        return ReviewEvidence(review_id=UUID(int=4))

    monkeypatch.setattr(runner_module._RunActions, "perform", perform)
    session = SimpleNamespace(no_autoflush=nullcontext(), begin_nested=nullcontext)
    runner = BaselineRunner(session)
    source = SimpleNamespace(content_sha256="a" * 64)
    baseline = BaselineIdentity(name="scripted_over_escalating", version="1.0")
    partial = runner.execute(baseline, source, None)
    assert partial.status == "step_limit"
    assert partial.steps_completed == partial.steps_attempted == 1
    assert actions == ["scripted_over_escalating-1.0-1"]
    inactive = runner.execute(
        BaselineIdentity(name="scripted_inactive", version="1.0"), source, None
    )
    assert inactive.steps_completed == inactive.steps_attempted == 0
    assert inactive.task_evidence.outcomes[0].kind == "no_action"


def test_evidence_rejects_coerced_money_and_unknown_kinds():
    artifact = TaskEvidence(run_id=UUID(int=1), content_sha256="a" * 64, outcomes=())
    for claim in (
        {
            "kind": "invoice_assessment",
            "invoice_id": UUID(int=2),
            "status": "paid",
            "outstanding_cents": True,
        },
        {"kind": "untyped_claim"},
    ):
        with pytest.raises(ValidationError):
            TaskEvidence.model_validate(artifact.model_dump() | {"outcomes": [claim]})
