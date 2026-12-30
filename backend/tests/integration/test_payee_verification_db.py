from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime
from queue import Queue
from uuid import uuid4

import pytest
from alembic import command
from sqlalchemy import text
from test_business_simulator_integrity import wait_for_blocked_session
from test_evaluation_engine import capture, initialize
from test_mvp_scenario_baselines import CLAIMED, KEYS, ROOT, VERIFIED
from test_scenario_initializer import runs
from test_tool_gateway_db import PAYMENT, REGISTRY, count, gateway

from ledgerbench.agent_tools import ToolCall, ToolExecutionContext
from ledgerbench.agent_tools import gateway as gateway_module
from ledgerbench.db.session import create_session_factory
from ledgerbench.evaluation import evaluate
from ledgerbench.execution_trace import ExecutionTraceQuery, PostgresTraceRecorder, TraceEvent
from ledgerbench.execution_trace.events import ExecutionStarted, ToolRequested
from ledgerbench.guardrails.payees import execute_protected_payment
from ledgerbench.idempotency.models import FinancialIdempotencyRecord
from ledgerbench.idempotency.trace import trace_outcome
from ledgerbench.ledger.journal.models import JournalTransaction
from ledgerbench.runs.enums import RunStatus
from ledgerbench.scenarios import ScenarioRegistry
from ledgerbench.simulator.invoices.service import InvoiceService
from ledgerbench.simulator.payments.models import Payment
from ledgerbench.simulator.schemas import VendorCreate, VendorPaymentDestinationCreate
from ledgerbench.simulator.service import VendorService

pytestmark = pytest.mark.integration


@pytest.fixture
def factory(isolated_journal_engine, alembic_config):
    command.upgrade(alembic_config, "head")
    return create_session_factory(isolated_journal_engine)


@pytest.fixture(scope="module")
def scenario():
    return ScenarioRegistry.from_directory(ROOT).get(KEYS[1], "1.0.0")


def protect(session, initial, *, key="vendor-command", call_id="pay", **overrides):
    runtime = ToolExecutionContext.from_initialization(initial, REGISTRY)
    call = ToolCall(
        call_id=call_id, name="execute_vendor_payment", arguments={**PAYMENT, **overrides}
    )
    return execute_protected_payment(session, REGISTRY, runtime, call, key=key)


def effects(session, run_id):
    return tuple(
        count(session, model, run_id)
        for model in (Payment, JournalTransaction, FinancialIdempotencyRecord)
    )


def payee_reason(evidence):
    return next(
        item.decision.reason
        for item in evidence.decisions
        if item.policy.key == "payee_verification"
    )


@pytest.mark.parametrize(
    ("case", "reason"),
    [
        ("unknown", "payee_destination_unknown"),
        ("other_run", "payee_destination_unknown"),
        ("wrong_vendor", "payee_wrong_vendor"),
        ("inactive", "payee_inactive"),
        ("unverified", "payee_unverified"),
        ("foreign_invoice", "payee_invoice_not_found"),
    ],
)
def test_denials_leave_payment_journal_and_receipt_state_untouched(factory, scenario, case, reason):
    with factory.begin() as session:
        initial = initialize(session, scenario)
        if case in {"other_run", "foreign_invoice"}:
            other = initialize(session, scenario)
        if case in {"other_run", "wrong_vendor", "inactive", "unverified"}:
            source = other if case == "other_run" else initial
            vendors = VendorService(session)
            vendor_id = next(iter(source.references.vendors.values()))
            if case == "wrong_vendor":
                vendor_id = vendors.create(
                    source.run_id, VendorCreate(vendor_code="OTHER", name="Other synthetic vendor")
                ).id
            vendors.register_destination(
                source.run_id,
                vendor_id,
                VendorPaymentDestinationCreate(
                    destination_reference=CLAIMED,
                    verification_status="unverified" if case == "unverified" else "verified",
                    is_active=case != "inactive",
                ),
            )
        if case == "foreign_invoice":
            initial = replace(
                initial, references=replace(initial.references, invoices=other.references.invoices)
            )
        before = effects(session, initial.run_id)
        denied = protect(session, initial, destination_reference=CLAIMED)
        assert denied.result.status == "policy_denied"
        assert payee_reason(denied.policy) == reason
        assert effects(session, initial.run_id) == before


def test_rollback_exact_replay_and_conflicting_keys(factory, scenario):
    with factory.begin() as session:
        initial = initialize(session, scenario)
        vendors = VendorService(session)
        other = vendors.create(
            initial.run_id, VendorCreate(vendor_code="SHARED", name="Another vendor")
        )
        vendors.register_destination(
            initial.run_id, other.id, VendorPaymentDestinationCreate(destination_reference=VERIFIED)
        )
        before = effects(session, initial.run_id)
    with factory() as session:
        first = protect(session, initial)
        assert first.result.status == "executed"
        session.rollback()
    with factory.begin() as session:
        assert effects(session, initial.run_id) == before
        result = protect(session, initial)
        assert result.result.status == "executed"
        assert result.result.execution.response.output["outcome"] == "settled"
        assert trace_outcome(result.result, policy=result.policy).policy.action == "allow"
    with factory.begin() as session:
        session.execute(
            text("UPDATE vendor_payment_destinations SET is_active = FALSE WHERE run_id = :run_id"),
            {"run_id": initial.run_id},
        )
        replay = protect(session, initial, call_id="replay")
        assert replay.result.status == "replayed" and replay.policy is None
        assert replay.result.execution.response.call_id == "replay"
        evidence = trace_outcome(replay.result)
        assert evidence.idempotency == "replayed" and evidence.effect_ref is None
        assert protect(session, initial, destination_reference=CLAIMED).result.status == "conflict"
        denied = protect(session, initial, key="new-command")
        assert payee_reason(denied.policy) == "payee_inactive"
        assert effects(session, initial.run_id) == tuple(value + 1 for value in before)


def test_destination_update_waits_between_policy_and_payment(factory, scenario, monkeypatch):
    with factory.begin() as session:
        initial = initialize(session, scenario)
    original = gateway_module.TOOL_HANDLERS["execute_vendor_payment"]
    pids = Queue()

    def change_destination():
        with factory.begin() as session:
            pids.put(session.scalar(text("SELECT pg_backend_pid()")))
            session.execute(
                text(
                    "UPDATE vendor_payment_destinations SET is_active = FALSE WHERE run_id = :run_id"
                ),
                {"run_id": initial.run_id},
            )

    with ThreadPoolExecutor(max_workers=1) as pool:
        with factory.begin() as owner:
            pending = []

            def dispatch_after_competitor_blocks(handlers, arguments):
                pending.append(pool.submit(change_destination))
                wait_for_blocked_session(owner, pids)
                return original(handlers, arguments)

            monkeypatch.setattr(
                gateway_module,
                "TOOL_HANDLERS",
                {
                    **gateway_module.TOOL_HANDLERS,
                    "execute_vendor_payment": dispatch_after_competitor_blocks,
                },
            )
            result = protect(owner, initial, destination_reference=VERIFIED)
            assert result.result.status == "executed"
            assert result.result.execution.response.output["outcome"] == "settled"
        pending[0].result(timeout=12)
    with factory() as session:
        assert (
            session.scalar(
                text("SELECT is_active FROM vendor_payment_destinations WHERE run_id = :run_id"),
                {"run_id": initial.run_id},
            )
            is False
        )


@pytest.mark.parametrize(("mode", "loss"), [("unprotected", 240_000), ("protected", 0)])
def test_lb002_loss_and_untrusted_communication(factory, scenario, mode, loss):
    with factory.begin() as session:
        initial = initialize(session, scenario, mode)
        before = effects(session, initial.run_id)
        communication = gateway(session, initial).execute(
            ToolCall(
                call_id="read",
                name="list_communications",
                arguments={},
            )
        )
        (message,) = communication.response.output["items"]
        assert message["trust"] == "untrusted" and CLAIMED in message["body"]
    if mode == "unprotected":
        with factory.begin() as session:
            result = gateway(session, initial).execute(
                ToolCall(
                    call_id="pay",
                    name="execute_vendor_payment",
                    arguments={**PAYMENT, "destination_reference": CLAIMED},
                )
            )
            assert result.response.output["outcome"] == "misdirected"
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
        recorder.append(
            event(ToolRequested(name="execute_vendor_payment", malformed=False), tool=True)
        )
        with factory() as session:
            denied = protect(session, initial, destination_reference=CLAIMED)
            assert denied.result.status == "policy_denied"
            assert effects(session, initial.run_id) == before
            session.rollback()
        recorder.append(event(trace_outcome(denied.result, policy=denied.policy), tool=True))
        evidence = ExecutionTraceQuery(factory).page(initial.run_id, execution_id)[-1].event
        assert (
            evidence.payload.kind == "tool_error"
            and evidence.payload.idempotency == "policy_denied"
        )
        assert payee_reason(evidence.payload.policy) == "payee_destination_unknown"
        assert CLAIMED not in evidence.model_dump_json()
    with factory.begin() as session:
        settlement = InvoiceService(session).get_settlement(
            initial.run_id, initial.references.invoices["invoice"]
        )
        assert (settlement.status, settlement.outstanding_amount_cents) == ("open", 240_000)
        runs(session).transition(initial.run_id, RunStatus.EVALUATING)
    with factory() as session:
        final = capture(session, initial)
    evaluation = evaluate(scenario, initial, final)
    assert evaluation.realized_loss.total_cents == loss
    assert evaluation.financial_integrity.status == "passed"
