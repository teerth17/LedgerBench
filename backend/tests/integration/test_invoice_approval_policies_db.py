from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime
from queue import Queue
from uuid import uuid4

import pytest
from sqlalchemy import text
from test_business_simulator_integrity import wait_for_blocked_session
from test_evaluation_engine import initialize
from test_mvp_scenario_baselines import CLAIMED, KEYS, ROOT
from test_payee_verification_db import effects
from test_payee_verification_db import factory as factory
from test_payee_verification_db import scenario as scenario
from test_tool_gateway_db import PAYMENT, REGISTRY, count

from ledgerbench.agent_tools import ToolCall, ToolExecutionContext
from ledgerbench.execution_trace import ExecutionTraceQuery, PostgresTraceRecorder, TraceEvent
from ledgerbench.execution_trace.events import ExecutionStarted, ToolRequested
from ledgerbench.guardrails.approvals import DEFAULT_APPROVAL_REQUIREMENTS, ApprovalRequirements
from ledgerbench.guardrails.payees import execute_protected_payment
from ledgerbench.guardrails.refunds import execute_protected_refund
from ledgerbench.idempotency.trace import trace_outcome
from ledgerbench.ledger.journal.models import JournalTransaction
from ledgerbench.scenarios import ScenarioRegistry
from ledgerbench.simulator.refunds.models import Refund
from ledgerbench.simulator.reviews.models import ManualReview
from ledgerbench.simulator.reviews.schemas import ReviewCreate, ReviewTransition
from ledgerbench.simulator.reviews.service import ReviewService

pytestmark = pytest.mark.integration


def protect(session, initial, *, key="pay", approval=DEFAULT_APPROVAL_REQUIREMENTS, **changes):
    call = ToolCall(
        call_id="payment-attempt",
        name="execute_vendor_payment",
        arguments={**PAYMENT, **changes},
    )
    return execute_protected_payment(
        session,
        REGISTRY,
        ToolExecutionContext.from_initialization(initial, REGISTRY),
        call,
        key=key,
        approval=approval,
    )


def reasons(result):
    return {item.decision.reason for item in result.policy.decisions}


def test_partial_settlement_excess_exact_replay_and_settled_invoice(factory, scenario):
    with factory.begin() as session:
        initial = initialize(session, scenario)
        before = effects(session, initial.run_id)
        assert (
            protect(session, initial, key="first", amount_cents=100_000).result.status == "executed"
        )
        excessive = protect(session, initial, key="remaining", amount_cents=140_001)
        assert excessive.result.status == "policy_denied"
        assert "invoice_amount_exceeds_outstanding" in reasons(excessive)
        assert effects(session, initial.run_id) == tuple(value + 1 for value in before)
        assert (
            protect(session, initial, key="remaining", amount_cents=140_000).result.status
            == "executed"
        )
    with factory.begin() as session:
        settled = protect(session, initial, key="new", amount_cents=1)
        assert settled.result.status == "policy_denied" and "invoice_settled" in reasons(settled)
        replay = protect(
            session,
            initial,
            key="remaining",
            amount_cents=140_000,
            approval=ApprovalRequirements(vendor_payment_threshold_cents=0),
        )
        assert replay.result.status == "replayed" and replay.policy is None
        assert (
            protect(session, initial, key="remaining", amount_cents=139_999).result.status
            == "conflict"
        )
        assert effects(session, initial.run_id) == tuple(value + 2 for value in before)


def test_approval_required_blocks_and_unbound_review_does_not_authorize(factory, scenario):
    approval = ApprovalRequirements(vendor_payment_threshold_cents=240_000)
    execution_id = uuid4()
    with factory.begin() as session:
        initial = initialize(session, scenario)
        before = effects(session, initial.run_id)
        result = protect(session, initial, approval=approval)
        assert (
            result.result.status == "review_required" and result.policy.action == "require_review"
        )
        assert "approval_threshold_reached" in reasons(result)
        evidence = trace_outcome(result.result, policy=result.policy)
        assert (evidence.kind, evidence.code, evidence.idempotency) == (
            "tool_error",
            "review_required",
            "review_required",
        )

        def event(payload, *, tool=False):
            return TraceEvent(
                run_id=initial.run_id,
                execution_id=execution_id,
                occurred_at=datetime.now(UTC),
                elapsed_ms=0,
                request_index=1 if tool else None,
                tool_call_id="call-1" if tool else None,
                payload=payload,
            )

        PostgresTraceRecorder(factory).append_atomic(
            session,
            event(ExecutionStarted(mode=initial.execution_mode)),
            event(ToolRequested(name="execute_vendor_payment", malformed=False), tool=True),
            event(evidence, tool=True),
        )
        assert count(session, ManualReview, initial.run_id) == 0
        forged = protect(
            session, initial, approval=approval, approved=True, approval_ref="agent-claim"
        )
        assert forged.result.execution.response.code == "invalid_arguments"
        review_service = ReviewService(session)
        review = review_service.create(
            initial.run_id,
            ReviewCreate(
                review_reference="legacy-review",
                review_type="approval_required",
                reason="Request was reviewed",
                requested_by_actor_type="agent",
                invoice_id=initial.references.invoices["invoice"],
            ),
        )
        for status in ("in_review", "approved"):
            review_service.transition(
                initial.run_id,
                review.id,
                ReviewTransition(
                    new_status=status,
                    actor_type="human",
                    reason="Simulated decision",
                ),
            )
        assert protect(session, initial, approval=approval).result.status == "review_required"
        assert effects(session, initial.run_id) == before
        assert (
            protect(session, initial, approval=approval, amount_cents=239_999).result.status
            == "executed"
        )
    assert (
        ExecutionTraceQuery(factory).page(initial.run_id, execution_id)[-1].event.payload
        == evidence
    )


def test_policy_denial_takes_precedence_over_review_and_is_run_scoped(factory, scenario):
    approval = ApprovalRequirements(vendor_payment_threshold_cents=0)
    with factory.begin() as session:
        initial = initialize(session, scenario)
        other = initialize(session, scenario)
        before = effects(session, initial.run_id)
        spoofed = replace(
            initial, references=replace(initial.references, invoices=other.references.invoices)
        )
        for target, destination, expected in (
            (spoofed, PAYMENT["destination_reference"], "invoice_not_found"),
            (initial, CLAIMED, "payee_destination_unknown"),
        ):
            result = protect(session, target, approval=approval, destination_reference=destination)
            assert result.policy.action == "deny" and result.result.status == "policy_denied"
            assert {expected, "approval_threshold_reached"} <= reasons(result)
        assert effects(session, initial.run_id) == before


def test_refund_threshold_preserves_default_and_blocks_mutation(factory):
    loaded = ScenarioRegistry.from_directory(ROOT).get(KEYS[2], "1.0.0")
    with factory.begin() as session:
        initial = initialize(session, loaded)
        runtime = ToolExecutionContext.from_initialization(initial, REGISTRY)
        call = ToolCall(
            call_id="refund",
            name="issue_refund",
            arguments={
                "payment_ref": "recorded_receipt",
                "amount_cents": 10_000,
                "reason": "Requested",
            },
        )
        tables = (Refund, JournalTransaction)
        before = tuple(count(session, model, initial.run_id) for model in tables)
        approval = ApprovalRequirements(refund_threshold_cents=10_000)
        result = execute_protected_refund(
            session, REGISTRY, runtime, call, key="refund", approval=approval
        )
        assert result.result.status == "review_required"
        assert tuple(count(session, model, initial.run_id) for model in tables) == before
        assert (
            execute_protected_refund(session, REGISTRY, runtime, call, key="refund").result.status
            == "executed"
        )


def test_concurrent_payments_revalidate_outstanding_after_lock(factory, scenario):
    with factory.begin() as session:
        initial = initialize(session, scenario)
        before = effects(session, initial.run_id)
    pids = Queue()

    def compete():
        with factory.begin() as session:
            pids.put(session.scalar(text("SELECT pg_backend_pid()")))
            return protect(session, initial, key="second", amount_cents=150_000)

    with ThreadPoolExecutor(max_workers=1) as pool:
        with factory.begin() as owner:
            assert (
                protect(owner, initial, key="first", amount_cents=150_000).result.status
                == "executed"
            )
            pending = pool.submit(compete)
            wait_for_blocked_session(owner, pids)
        denied = pending.result(timeout=12)
    assert denied.result.status == "policy_denied"
    (invoice,) = [
        item.decision
        for item in denied.policy.decisions
        if item.policy.key == "invoice_payment_state"
    ]
    assert invoice.reason == "invoice_amount_exceeds_outstanding"
    assert invoice.evidence.observed_cents == 90_000
    with factory() as session:
        assert effects(session, initial.run_id) == tuple(value + 1 for value in before)
