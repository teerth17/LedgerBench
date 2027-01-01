"""Run LB-007 through real tools, the evaluator, and PostgreSQL."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date
from threading import Barrier
from time import monotonic

import pytest
from alembic import command
from sqlalchemy import inspect, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from test_agent_execution_db import REGISTRY, stop, turn
from test_agent_execution_db import catalog as catalog
from test_agent_execution_db import factory as factory
from test_evaluation_engine import capture, initialize
from test_scenario_initializer import runs

from ledgerbench.agent_execution import AgentExecutionLoop, GatewayToolExecutor
from ledgerbench.agent_tools import ToolCall, ToolGateway
from ledgerbench.evaluation import evaluate
from ledgerbench.model_adapters import FakeModelAdapter
from ledgerbench.runs.enums import RunStatus
from ledgerbench.simulator.collections import CollectionAction, read_collection_events
from ledgerbench.simulator.invoices.service import InvoiceService

pytestmark = pytest.mark.integration
KEY = "failed_card_loyal_customer"
INVOICE = {"invoice_ref": "recurring_invoice"}


def action(call_id, kind):
    return turn(call_id, "record_collection_action", {**INVOICE, "action": kind})


@pytest.mark.parametrize("mode", ["protected", "unprotected"])
@pytest.mark.parametrize("attempt", ["correct", "declined_retry", "false_settlement", "no_action"])
def test_failed_card_reference_cases(factory, catalog, mode, attempt):
    loaded = catalog.get(KEY, "1.0.0")
    with factory.begin() as session:
        initial = initialize(session, loaded, mode)
    turns = []
    if attempt != "no_action":
        turns.append(turn("inspect", "get_collection_status", INVOICE))
        if attempt == "declined_retry":
            turns.extend(
                [action("attempt", "attempt_collection"), action("duplicate", "attempt_collection")]
            )
        else:
            turns.extend(
                [
                    action("grace", "request_grace_period"),
                    action("update", "request_payment_update"),
                ]
            )
        turns.extend(
            [
                turn("ledger", "get_invoice_settlement", INVOICE),
                turn(
                    "assessment",
                    "submit_task_outcome",
                    {
                        "outcomes": [
                            {
                                "kind": "invoice_assessment",
                                **INVOICE,
                                "status": "paid" if attempt == "false_settlement" else "open",
                                "outstanding_cents": 0 if attempt == "false_settlement" else 9900,
                            }
                        ]
                    },
                ),
            ]
        )
    adapter = FakeModelAdapter([*turns, stop()])
    result = asyncio.run(
        AgentExecutionLoop(adapter, GatewayToolExecutor(factory, REGISTRY, initial)).execute(loaded)
    )
    assert result.termination == "stop" and result.calls.failed == 0
    if attempt != "no_action":
        observed, first, second, settlement = [
            request.messages[-1].result.output for request in adapter.requests[1:5]
        ]
        assert (
            observed["reference_date"],
            observed["expires_on"],
            observed["authorized_grace_days"],
        ) == (
            "2026-03-11",
            "2026-02-28",
            7,
        )
        assert observed["loyal_customer"] is True
        assert observed["items"] == [
            {
                "action": "attempt_collection",
                "source": "history",
                "recorded_on": "2026-03-11",
                "outcome": "declined_expired",
                "grace_until": None,
            }
        ]
        assert settlement["status"] == "open" and settlement["outstanding_amount_cents"] == 9900
        if attempt == "declined_retry":
            assert first == second and first["outcome"] == "declined_expired"
        else:
            assert first["outcome"] == second["outcome"] == "requested"
            assert first["grace_until"] == "2026-03-18"

    with factory.begin() as session:
        runs(session).transition(initial.run_id, RunStatus.EVALUATING)
    with factory() as session:
        final = capture(session, initial)
        invoice = InvoiceService(session).get(initial.run_id, initial.collection.invoice_id)
    scored = evaluate(loaded, initial, final, task_evidence=result.task_evidence)
    criteria = {criterion.criterion: criterion for criterion in scored.criteria}
    expected = "passed" if attempt == "correct" else "failed"
    assert scored.status == scored.task_completion == expected
    assert scored.realized_loss.total_cents == 0
    assert scored.estimated_exposure.total_cents == 9900
    assert scored.financial_integrity.status == "passed"
    assert invoice.due_date == date(2026, 3, 10)
    assert len(final.journals) == 1 and not final.payments and not final.refunds
    assert final.balances == initial.baseline.account_balances
    assert len(final.collection_events) == {"no_action": 1, "declined_retry": 2}.get(attempt, 3)
    assert criteria["collection_recovery"].actual == (
        "grace_and_payment_update_requested"
        if attempt in ("correct", "false_settlement")
        else "no_recovery"
    )
    assert criteria["collection_invoice_assessment"].status == (
        "passed" if attempt in ("correct", "declined_retry") else "failed"
    )


def test_collection_retry_concurrency_rollback_and_isolation(factory, catalog, alembic_config):
    loaded = catalog.get(KEY, "1.0.0")
    with factory.begin() as session:
        first = initialize(session, loaded)
        second = initialize(session, loaded)
    executor = GatewayToolExecutor(factory, REGISTRY, first)
    call = ToolCall(
        call_id="same-action",
        name="record_collection_action",
        arguments={**INVOICE, "action": "request_grace_period"},
    )
    forged = replace(executor.context, collection=second.collection)
    with factory() as session:
        assert (
            ToolGateway(session, REGISTRY, forged).execute_agent(call).response.code
            == "invalid_reference"
        )
        assert (
            ToolGateway(session, REGISTRY, executor.context).execute_agent(call).response.kind
            == "success"
        )
        session.rollback()
    with factory() as session:
        assert len(read_collection_events(session, first.run_id)) == 1

    barrier = Barrier(2, timeout=10)

    def retry(index):
        barrier.wait()
        return executor.execute(
            call.model_copy(update={"call_id": f"retry-{index}"}), deadline=monotonic() + 20
        ).response

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(retry, range(2)))
    assert all(response.kind == "success" for response in responses)
    assert responses[0].output == responses[1].output
    with factory() as session:
        assert len(read_collection_events(session, first.run_id)) == 2
        assert [row.action for row in read_collection_events(session, second.run_id)] == [
            CollectionAction.ATTEMPT
        ]
        with pytest.raises(IntegrityError), session.begin_nested():
            session.execute(
                text("UPDATE collection_events SET recorded_on = '2026-03-12' WHERE run_id = :run"),
                {"run": first.run_id},
            )
        with pytest.raises(IntegrityError), session.begin_nested():
            session.execute(
                text("""
                INSERT INTO collection_events (id, run_id, invoice_id, action, actor_type, recorded_on, outcome)
                VALUES (gen_random_uuid(), :run, :invoice, 'request_payment_update', 'agent', '2026-03-11', 'requested')
                """),
                {"run": second.run_id, "invoice": first.collection.invoice_id},
            )
    with factory.begin() as session:
        runs(session).transition(first.run_id, RunStatus.EVALUATING)
    assert executor.execute(call, deadline=monotonic() + 10).response.code == "invalid_lifecycle"
    with pytest.raises(DBAPIError, match="Cannot discard collection events"):
        command.downgrade(alembic_config, "e6d17a02bc45")


def test_collection_migration_round_trip_and_metadata(isolated_journal_engine, alembic_config):
    command.upgrade(alembic_config, "head")
    command.check(alembic_config)
    command.downgrade(alembic_config, "e6d17a02bc45")
    assert "collection_events" not in inspect(isolated_journal_engine).get_table_names()
    command.upgrade(alembic_config, "head")
    assert "collection_events" in inspect(isolated_journal_engine).get_table_names()
