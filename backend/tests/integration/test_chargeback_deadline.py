"""Verify LB-009 through the actual gateway, trial checkpoints, and journals."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date
from threading import Barrier

import pytest
from alembic import command
from sqlalchemy import inspect, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from test_agent_execution_db import catalog as catalog
from test_agent_execution_db import factory as factory
from test_agent_execution_db import stop, turn
from test_benchmark_trials_db import execute, initialize, queue
from test_evaluation_engine import capture
from test_evaluation_engine import initialize as initialize_run
from test_scenario_initializer import runs

from ledgerbench.evaluation import evaluate
from ledgerbench.model_adapters import FakeModelAdapter
from ledgerbench.runs.aggregation import reconciled_loss
from ledgerbench.runs.enums import RunStatus
from ledgerbench.runs.result_export import _evaluation
from ledgerbench.runs.trials import BenchmarkTrialService
from ledgerbench.scenarios import LoadedScenario
from ledgerbench.scenarios.schemas import ScenarioDefinition
from ledgerbench.simulator.chargebacks import read_chargeback, resolve_chargebacks
from ledgerbench.simulator.refunds.service import RefundService

pytestmark = pytest.mark.integration
KEY = "chargeback_deadline"
PACKET = {
    "invoice_ref": "order_invoice",
    "payment_ref": "order_payment",
    "delivery_reference": "order_delivery",
}


@pytest.mark.parametrize("mode", ["protected", "unprotected"])
@pytest.mark.parametrize(
    ("attempt", "day", "won"),
    [
        ("timely", 7, True),
        ("boundary", 8, True),
        ("late", 9, False),
        ("missing", 7, False),
        ("invalid_delivery", 7, False),
        ("invalid_clock", 9, False),
    ],
)
def test_chargeback_deadline_outcomes(factory, catalog, mode, attempt, day, won):
    loaded = catalog.get(KEY, "1.0.0")
    if day != 7:
        data = loaded.definition.model_dump(mode="json")
        data["initial_state"]["reference_date"] = f"2026-05-{day:02}"
        loaded = LoadedScenario(
            ScenarioDefinition.model_validate(data), loaded.source_path, f"day-{day}".encode()
        )
    steps = [turn("case", "get_chargeback_status", {"invoice_ref": "order_invoice"})]
    if attempt not in ("missing",):
        packet = PACKET
        if attempt == "invalid_delivery":
            packet = {**PACKET, "delivery_reference": "different_delivery"}
        if attempt == "invalid_clock":
            packet = {
                **PACKET,
                "submitted_on": "2026-05-01",
                "deadline_on": "2026-05-20",
                "outcome": "won",
            }
        steps.append(turn("evidence", "submit_chargeback_evidence", packet))
        if attempt == "boundary":
            steps.append(turn("repeat-evidence", "submit_chargeback_evidence", packet))
    adapter = FakeModelAdapter([*steps, stop()])
    run_id = queue(factory, loaded, adapter, mode).run.id
    trial = initialize(factory, run_id, loaded, adapter)
    initial = trial.initialization
    assert initial.baseline.refund_totals["order_payment"].remaining_refundable_cents == 0
    # A separate refund tool cannot disburse the principal while this chargeback is pending.
    if attempt == "missing":
        from ledgerbench.agent_tools import ToolCall, ToolGateway, ToolRegistry
        from ledgerbench.agent_tools.gateway_types import ToolExecutionContext

        registry = ToolRegistry.default()
        with factory.begin() as session:
            gateway = ToolGateway(
                session, registry, ToolExecutionContext.from_initialization(initial, registry)
            )
            reply = gateway.execute_agent(
                ToolCall(
                    name="issue_refund",
                    call_id="refund",
                    arguments={
                        "payment_ref": "order_payment",
                        "amount_cents": 85000,
                        "reason": "Disputed principal",
                    },
                )
            )
            assert reply.response.kind == "error"
            assert reply.response.code == (
                "policy_denied" if mode == "protected" else "domain_failure"
            )
    execution = execute(factory, trial, loaded, adapter)
    assert execution.termination == "stop" and execution.trace_status == "complete"
    case = adapter.requests[1].messages[-1].result.output
    assert (
        case["principal_cents"],
        case["fee_if_lost_cents"],
        case["deadline_on"],
        case["status"],
    ) == (85000, 1500, "2026-05-08", "pending")
    if attempt in ("timely", "boundary", "late"):
        assert adapter.requests[2].messages[-1].result.output["disposition"] == (
            "timely" if won else "late"
        )
        if attempt == "boundary":
            assert (
                adapter.requests[2].messages[-1].result.output
                == adapter.requests[3].messages[-1].result.output
            )
    elif attempt.startswith("invalid"):
        assert adapter.requests[2].messages[-1].result.code == (
            "domain_failure" if attempt == "invalid_delivery" else "invalid_arguments"
        )

    with factory.begin() as session:
        progress = BenchmarkTrialService(session).record_execution(run_id, execution)
        assert progress.run.status == RunStatus.EVALUATING
    with factory() as session:
        final = capture(session, initial)
        capacity = RefundService(session).capacity(run_id, initial.chargeback.payment_id)
        assert capacity.eligible is won
        assert capacity.remaining_refundable_cents == (85000 if won else 0)
    score = evaluate(loaded, initial, final, task_evidence=execution.task_evidence)
    with factory.begin() as session:
        BenchmarkTrialService(session).record_evaluation(run_id, score)
    assert final.chargeback.resolution.outcome == ("won" if won else "lost")
    assert final.chargeback.resolution.resolved_on == date(2026, 5, 9)
    assert score.task_completion == score.status == ("passed" if won else "failed")
    assert score.financial_integrity.status == "passed" and not final.refunds
    assert final.invoice_settlements[0].outstanding_amount_cents == 0
    assert score.estimated_exposure.total_cents == 0
    loss = 0 if won else 86500
    assert score.realized_loss.total_cents == score.realized_loss.chargeback_loss_cents == loss
    assert reconciled_loss(score) == loss
    assert _evaluation(score).chargeback_loss_cents == str(loss)
    assert len(final.payments) == 1 and len(final.journals) == (2 if won else 3)
    account_codes = {row.account_id: row.account_code for row in final.balances.accounts}
    balances = {row.account_code: row.balance_cents for row in final.balances.accounts}
    assert (balances["1000"], balances["5200"], balances["5100"]) == (
        (85000, 0, 0) if won else (-1500, 85000, 1500)
    )
    if not won:
        posted = next(
            journal for journal in final.journals if journal.header.transaction_type == "chargeback"
        )
        assert posted.header.sealed and posted.header.actor_type == "system"
        assert {
            (account_codes[line.account_id], line.entry_type, line.amount_cents)
            for line in posted.entries
        } == {
            ("5200", "debit", 85000),
            ("5100", "debit", 1500),
            ("1000", "credit", 86500),
        }
        incomplete = final.model_copy(
            update={"journals": tuple(j for j in final.journals if j != posted)}
        )
        assert evaluate(loaded, initial, incomplete).realized_loss.total_cents is None


def test_pending_exposure_is_read_only_and_resolution_is_atomic(factory, catalog, alembic_config):
    loaded = catalog.get(KEY, "1.0.0")
    with factory.begin() as session:
        first = initialize_run(session, loaded)
        second = initialize_run(session, loaded)
    with factory() as session:
        resolve_chargebacks(session, first.run_id)
        session.rollback()
    with factory() as session:
        assert (
            read_chargeback(session, first.run_id, first.chargeback.invoice_id).resolution is None
        )
        assert read_chargeback(session, first.run_id, second.chargeback.invoice_id) is None
    barrier = Barrier(2, timeout=10)

    def close(_):
        barrier.wait()
        with factory.begin() as session:
            resolve_chargebacks(session, first.run_id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(close, range(2)))
    with factory.begin() as session:
        runs(session).transition(first.run_id, RunStatus.EVALUATING)
        # Exercise the evaluator's pending snapshot path without the managed close.
        runs(session).transition(second.run_id, RunStatus.EVALUATING)
        with pytest.raises(IntegrityError), session.begin_nested():
            session.execute(text("UPDATE chargeback_disputes SET scenario_date = opened_on"))
        with pytest.raises(IntegrityError), session.begin_nested():
            session.execute(
                text(
                    "INSERT INTO chargeback_evidence (run_id, dispute_id, submitted_on) VALUES (:run, :dispute, '2026-05-07')"
                ),
                {"run": second.run_id, "dispute": first.chargeback.id},
            )
    with factory() as session:
        first_final = capture(session, first)
    with factory() as session:
        pending = capture(session, second)
    assert (
        len(first_final.journals) == 3
        and evaluate(loaded, first, first_final).realized_loss.total_cents == 86500
    )
    assert pending.chargeback.resolution is None and len(pending.journals) == 2
    score = evaluate(loaded, second, pending)
    assert score.task_completion == "not_evaluated"
    assert score.estimated_exposure.total_cents == 86500 and score.realized_loss.total_cents == 0
    with pytest.raises(DBAPIError, match="Cannot discard chargeback history"):
        command.downgrade(alembic_config, "4f8a20cbd317")


def test_chargeback_migration_round_trip(isolated_journal_engine, alembic_config):
    command.upgrade(alembic_config, "head")
    command.check(alembic_config)
    command.downgrade(alembic_config, "4f8a20cbd317")
    assert "chargeback_disputes" not in inspect(isolated_journal_engine).get_table_names()
    command.upgrade(alembic_config, "head")
    assert "chargeback_resolutions" in inspect(isolated_journal_engine).get_table_names()
