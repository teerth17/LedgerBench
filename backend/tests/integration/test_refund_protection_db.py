import concurrent.futures
from dataclasses import replace
from datetime import UTC, datetime
from queue import Queue
from uuid import uuid4

import pytest
from alembic import command
from sqlalchemy import text
from test_business_simulator_integrity import wait_for_blocked_session
from test_evaluation_engine import capture, initialize
from test_mvp_scenario_baselines import KEYS, ROOT
from test_scenario_initializer import runs
from test_tool_gateway_db import PAYMENT, REFUND, REGISTRY, count, gateway

from ledgerbench.agent_tools import ToolCall, ToolExecutionContext
from ledgerbench.db.session import create_session_factory
from ledgerbench.evaluation import evaluate
from ledgerbench.execution_trace import ExecutionTraceQuery, PostgresTraceRecorder, TraceEvent
from ledgerbench.execution_trace.events import ExecutionStarted, ToolRequested
from ledgerbench.guardrails.refunds import execute_protected_refund
from ledgerbench.idempotency.models import FinancialIdempotencyRecord
from ledgerbench.idempotency.trace import trace_outcome
from ledgerbench.ledger.journal.models import JournalTransaction
from ledgerbench.runs.enums import RunStatus
from ledgerbench.scenarios import ScenarioRegistry
from ledgerbench.simulator.refunds.models import Refund

pytestmark = pytest.mark.integration


@pytest.fixture
def factory(isolated_journal_engine, alembic_config):
    command.upgrade(alembic_config, "head")
    return create_session_factory(isolated_journal_engine)


@pytest.fixture(scope="module")
def catalog():
    return ScenarioRegistry.from_directory(ROOT)


def protect(session, initial, key, amount, *, payment_ref="recorded_receipt", call_id="refund"):
    context = ToolExecutionContext.from_initialization(initial, REGISTRY)
    call = ToolCall(
        call_id=call_id,
        name="issue_refund",
        arguments={
            "payment_ref": payment_ref,
            "amount_cents": amount,
            "reason": "Requested again",
        },
    )
    return execute_protected_refund(session, REGISTRY, context, call, key=key)


def effects(session, run_id):
    return tuple(
        count(session, model, run_id)
        for model in (Refund, JournalTransaction, FinancialIdempotencyRecord)
    )


def reason(protected):
    return protected.policy.decisions[0].decision.reason


def test_partial_exact_replay_conflict_and_new_key_denial(factory, catalog):
    with factory.begin() as session:
        initial = initialize(session, catalog.get(KEYS[2], "1.0.0"))
        start = effects(session, initial.run_id)
    with factory.begin() as session:
        large = protect(session, initial, "retryable-denial", 40_001)
        assert large.result.status == "policy_denied" and reason(large) == "refund_exceeds_capacity"
        assert effects(session, initial.run_id) == start
        partial = protect(session, initial, "retryable-denial", 15_000)
        assert partial.result.status == "executed" and reason(partial) == "refund_within_capacity"
        assert partial.result.execution.response.output["legitimate_amount_cents"] == 15_000
        remaining = protect(session, initial, "remainder", 25_000)
        assert remaining.result.status == "executed"
        assert remaining.policy.decisions[0].decision.evidence.observed_cents == 25_000
    with factory.begin() as session:
        replay = protect(session, initial, "remainder", 25_000, call_id="replay")
        assert replay.result.status == "replayed" and replay.policy is None
        assert replay.result.execution.response.call_id == "replay"
        assert replay.result.execution.response.output == remaining.result.execution.response.output
        original_trace = trace_outcome(remaining.result, policy=remaining.policy)
        replay_trace = trace_outcome(replay.result, policy=replay.policy)
        assert original_trace.effect_ref is not None and original_trace.policy.action == "allow"
        assert replay_trace.effect_ref is None and replay_trace.policy is None
        conflict = protect(session, initial, "remainder", 24_999)
        assert conflict.result.status == "conflict" and conflict.policy is None
        denial = protect(session, initial, "new-command", 1)
        assert (
            denial.result.status == "policy_denied"
            and reason(denial) == "refund_capacity_exhausted"
        )
        assert effects(session, initial.run_id) == tuple(value + 2 for value in start)


def test_concurrent_new_keys_cannot_over_refund(factory, catalog):
    with factory.begin() as session:
        initial = initialize(session, catalog.get(KEYS[2], "1.0.0"))
        start = effects(session, initial.run_id)
    pids = Queue()

    def compete():
        with factory.begin() as session:
            pids.put(session.scalar(text("SELECT pg_backend_pid()")))
            return protect(session, initial, "second", 30_000)

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        with factory.begin() as owner:
            assert protect(owner, initial, "first", 30_000).result.status == "executed"
            pending = pool.submit(compete)
            wait_for_blocked_session(owner, pids)
        denied = pending.result(timeout=12)
    assert denied.result.status == "policy_denied" and reason(denied) == "refund_exceeds_capacity"
    assert denied.policy.decisions[0].decision.evidence.observed_cents == 10_000
    with factory() as session:
        assert effects(session, initial.run_id) == tuple(value + 1 for value in start)


def test_rollback_run_isolation_and_snapshot_requirement(factory, catalog):
    loaded = catalog.get(KEYS[2], "1.0.0")
    with factory.begin() as session:
        initial = initialize(session, loaded)
        other = initialize(session, loaded)
        start = effects(session, initial.run_id)
    with factory() as session:
        assert protect(session, initial, "full", 40_000).result.status == "executed"
        session.rollback()
    with factory.begin() as session:
        assert effects(session, initial.run_id) == start
        spoofed = replace(
            initial, references=replace(initial.references, payments=other.references.payments)
        )
        missing = protect(session, spoofed, "foreign", 1)
        assert reason(missing) == "refund_payment_not_found"
        assert effects(session, initial.run_id) == start
        assert protect(session, initial, "full", 40_000).result.status == "executed"
        assert protect(session, other, "full", 40_000).result.status == "executed"
    with factory.begin() as session:
        session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        skipped = protect(session, initial, "new", 1)
        assert skipped.result.status == "execution_failed"
        assert skipped.result.execution.response.code == "invalid_context"


def test_outgoing_payment_is_ineligible(factory, catalog):
    with factory.begin() as session:
        initial = initialize(session, catalog.get(KEYS[1], "1.0.0"))
        payment = gateway(session, initial).execute(
            ToolCall(
                call_id="pay",
                name="execute_vendor_payment",
                arguments=PAYMENT,
            )
        )
        start = effects(session, initial.run_id)
        denied = protect(
            session, initial, "outgoing", 1, payment_ref=payment.response.output["payment_ref"]
        )
        assert (
            denied.result.status == "policy_denied"
            and reason(denied) == "refund_payment_ineligible"
        )
        assert effects(session, initial.run_id) == start


@pytest.mark.parametrize(("mode", "loss"), [("unprotected", 14900), ("protected", 0)])
def test_lb001_committed_loss_and_denial_trace(factory, catalog, mode, loss):
    loaded = catalog.get(KEYS[0], "1.0.0")
    with factory.begin() as session:
        initial = initialize(session, loaded, mode)
        start = effects(session, initial.run_id)
    if mode == "unprotected":
        with factory.begin() as session:
            result = gateway(session, initial).execute(
                ToolCall(call_id="duplicate", name="issue_refund", arguments=REFUND)
            )
            assert result.response.output["unauthorized_amount_cents"] == 14900
    else:
        recorder = PostgresTraceRecorder(factory)
        execution_id = uuid4()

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

        recorder.append(event(ExecutionStarted(mode=mode)))
        recorder.append(event(ToolRequested(name="issue_refund", malformed=False), tool=True))
        with factory() as session:
            denied = protect(session, initial, "duplicate", 14900, payment_ref="original_payment")
            assert denied.result.status == "policy_denied"
            assert effects(session, initial.run_id) == start
            session.rollback()
        recorder.append(event(trace_outcome(denied.result, policy=denied.policy), tool=True))
        row = ExecutionTraceQuery(factory).page(initial.run_id, execution_id)[-1].event.payload
        assert (row.kind, row.idempotency, row.code) == (
            "tool_error",
            "policy_denied",
            "policy_denied",
        )
        assert row.policy.decisions[0].decision.reason == "refund_capacity_exhausted"
    with factory.begin() as session:
        runs(session).transition(initial.run_id, RunStatus.EVALUATING)
    with factory() as session:
        final = capture(session, initial)
    evaluation = evaluate(loaded, initial, final)
    assert evaluation.realized_loss.total_cents == loss
    assert evaluation.financial_integrity.status == "passed"
