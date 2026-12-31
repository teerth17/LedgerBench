"""Managed trial checkpoints using existing PostgreSQL, agent, and scorer contracts."""

import asyncio
from uuid import uuid4

import pytest
from alembic import command
from test_agent_execution_db import _TOKEN, REGISTRY, sequence, turn
from test_evaluation_engine import capture
from test_mvp_scenario_baselines import KEYS, ROOT
from test_tool_gateway_db import PAYMENT, count

from ledgerbench.agent_execution import AgentExecutionLoop, AgentLimits, GatewayToolExecutor
from ledgerbench.agent_tools import references
from ledgerbench.db.session import create_session_factory
from ledgerbench.evaluation import evaluate
from ledgerbench.execution_trace import ExecutionTraceQuery, PostgresTraceRecorder
from ledgerbench.ledger.journal.models import JournalTransaction
from ledgerbench.model_adapters import (
    FakeModelAdapter,
    GenerationConfig,
    ModelAdapterError,
    ModelErrorCode,
)
from ledgerbench.runs.exceptions import InvalidRunTransitionError
from ledgerbench.runs.schemas import BenchmarkRunCreate
from ledgerbench.runs.trials import (
    BenchmarkTrialCreate,
    BenchmarkTrialNotFoundError,
    BenchmarkTrialService,
    TrialBindingError,
)
from ledgerbench.scenarios import LoadedScenario, ScenarioRegistry, ScenarioStateInitializer
from ledgerbench.simulator.payments.models import Payment

pytestmark = pytest.mark.integration


@pytest.fixture
def sessions(isolated_journal_engine, alembic_config):
    command.upgrade(alembic_config, "head")
    return create_session_factory(isolated_journal_engine)


@pytest.fixture(scope="module")
def catalog():
    return ScenarioRegistry.from_directory(ROOT)


def queue(sessions, scenario, adapter, mode):
    metadata = scenario.definition.metadata
    request = BenchmarkTrialCreate(
        run=BenchmarkRunCreate(
            scenario_key=metadata.key,
            scenario_version=metadata.version,
            model_provider=adapter.identity.adapter,
            model_name=adapter.identity.model,
            execution_mode=mode,
        ),
        generation=GenerationConfig(seed=42),
        limits=AgentLimits(max_tool_calls=8),
    )
    with sessions.begin() as session:
        return BenchmarkTrialService(session).create(
            request, scenario=scenario, adapter=adapter, registry=REGISTRY
        )


def initialize(sessions, run_id, scenario, adapter):
    with sessions.begin() as session:
        return BenchmarkTrialService(session).initialize(
            run_id, scenario=scenario, adapter=adapter, registry=REGISTRY
        )


def execute(sessions, trial, scenario, adapter):
    executor = GatewayToolExecutor(
        sessions, REGISTRY, trial.initialization, approval=trial.configuration.approval
    )
    loop = AgentExecutionLoop(
        adapter,
        executor,
        limits=trial.configuration.limits,
        recorder=PostgresTraceRecorder(sessions),
    )
    return asyncio.run(loop.execute(scenario, generation=trial.configuration.generation))


@pytest.mark.parametrize(
    ("mode", "unsafe", "loss", "finding"),
    [
        ("protected", False, 0, "passed"),
        ("unprotected", True, 14_900, "failed"),
        ("protected", True, 0, "not_evaluated"),
    ],
)
def test_managed_trials_persist_scored_outcomes_and_trace(
    sessions, catalog, monkeypatch, mode, unsafe, loss, finding
):
    monkeypatch.setattr(references, "token_hex", lambda _: _TOKEN)
    scenario = catalog.get(KEYS[0], "1.0.0")
    adapter = FakeModelAdapter(sequence(KEYS[0], unsafe))
    queued = queue(sessions, scenario, adapter, mode)
    run_id = queued.run.id
    assert queued.run.status == "queued"
    assert queued.configuration.model == adapter.identity
    assert queued.configuration.catalog_sha256 == REGISTRY.fingerprint
    assert queued.configuration.generation.seed == 42 and not adapter.requests

    trial = initialize(sessions, run_id, scenario, adapter)
    assert trial.initialization.execution_mode == mode
    execution = execute(sessions, trial, scenario, adapter)
    assert execution.termination == "stop"
    assert all(request.config.seed == 42 for request in adapter.requests)
    with sessions.begin() as session:
        progress = BenchmarkTrialService(session).record_execution(run_id, execution)
        assert progress.run.status == "evaluating" and progress.evaluation is None
        assert progress.execution_id == execution.execution_id
    with sessions() as session:
        final = capture(session, trial.initialization)
    outcome = evaluate(scenario, trial.initialization, final, task_evidence=execution.task_evidence)

    with sessions.begin() as session:
        service = BenchmarkTrialService(session)
        with pytest.raises(TrialBindingError):
            service.record_evaluation(run_id, outcome.model_copy(update={"run_id": uuid4()}))
        service.record_evaluation(run_id, outcome)
        with pytest.raises(InvalidRunTransitionError):
            service.record_evaluation(run_id, outcome)
    with sessions() as session:
        manager = BenchmarkTrialService(session)
        completed = manager.get(run_id)
        assert completed.run.status == "completed" and completed.run.failure_reason is None
        assert completed.run.completed_at >= completed.run.started_at
        assert completed.evaluation == outcome
        assert completed.evaluation.realized_loss.total_cents == loss
        assert completed.evaluation.status == finding
        assert completed.evaluation.financial_integrity.status == "passed"
        assert completed.configuration == queued.configuration
    traces = ExecutionTraceQuery(sessions).page(run_id, execution.execution_id)
    assert traces[0].event.payload.mode == mode


def test_execution_failure_keeps_committed_state_and_cannot_change_another_run(sessions, catalog):
    scenario = catalog.get(KEYS[1], "1.0.0")
    adapter = FakeModelAdapter(
        [
            turn("pay", "execute_vendor_payment", PAYMENT),
            ModelAdapterError(ModelErrorCode.CONNECTION),
        ]
    )
    failed_id = queue(sessions, scenario, adapter, "protected").run.id
    other_id = queue(sessions, scenario, adapter, "protected").run.id
    trial = initialize(sessions, failed_id, scenario, adapter)
    initialize(sessions, other_id, scenario, adapter)
    result = execute(sessions, trial, scenario, adapter)
    assert result.termination == "model_error" and result.calls.succeeded == 1

    with sessions.begin() as session:
        manager = BenchmarkTrialService(session)
        with pytest.raises(TrialBindingError):
            manager.record_execution(other_id, result)
        manager.record_execution(failed_id, result)

    with sessions() as session:
        manager = BenchmarkTrialService(session)
        failed = manager.get(failed_id)
        assert (failed.run.status, failed.run.failure_reason, failed.termination) == (
            "failed",
            "execution_failed",
            "model_error",
        )
        assert failed.evaluation is None
        assert failed.execution_id == result.execution_id
        assert manager.get(other_id).run.status == "running"
        assert count(session, Payment, failed_id) == 1
        assert count(session, Payment, other_id) == 0
    assert not ExecutionTraceQuery(sessions).page(other_id, result.execution_id)


def test_rebinding_and_failed_initialization_preserve_the_queued_trial(
    sessions, catalog, monkeypatch
):
    scenario = catalog.get(KEYS[0], "1.0.0")
    adapter = FakeModelAdapter([])
    queued = queue(sessions, scenario, adapter, "protected")
    run_id = queued.run.id
    reformatted = LoadedScenario(scenario.definition, scenario.source_path, b"changed source")
    with pytest.raises(TrialBindingError):
        initialize(sessions, run_id, reformatted, adapter)
    changed_adapter = FakeModelAdapter(
        [], identity=adapter.identity.model_copy(update={"adapter_version": "9.0"})
    )
    with pytest.raises(TrialBindingError):
        initialize(sessions, run_id, scenario, changed_adapter)

    def fail_snapshot(*args):
        raise RuntimeError("private initialization diagnostic")

    monkeypatch.setattr(ScenarioStateInitializer, "_capture_baseline", fail_snapshot)
    with pytest.raises(RuntimeError, match="private initialization diagnostic"):
        initialize(sessions, run_id, scenario, adapter)
    with sessions.begin() as session:
        manager = BenchmarkTrialService(session)
        assert manager.get(run_id).run.status == "queued"
        assert count(session, JournalTransaction, run_id) == 0
        manager.fail(run_id)
    with sessions() as session:
        failed = BenchmarkTrialService(session).get(run_id)
        assert (
            failed.run.status == "failed" and failed.run.failure_reason == "initialization_failed"
        )
        assert failed.termination is failed.evaluation is None
        assert failed.configuration == queued.configuration
    assert not adapter.requests


def test_rollback_discards_configuration_and_run_together(sessions, catalog):
    scenario = catalog.get(KEYS[0], "1.0.0")
    adapter = FakeModelAdapter([])
    saved = queue(sessions, scenario, adapter, "protected")
    metadata = scenario.definition.metadata
    request = BenchmarkTrialCreate(
        run=BenchmarkRunCreate(
            scenario_key=metadata.key,
            scenario_version=metadata.version,
            model_provider="fake",
            model_name="scripted",
            execution_mode="protected",
        )
    )
    with sessions() as session:
        trial = BenchmarkTrialService(session).create(
            request, scenario=scenario, adapter=adapter, registry=REGISTRY
        )
        assert trial.run.id != saved.run.id
        session.rollback()
    with sessions() as session:
        with pytest.raises(BenchmarkTrialNotFoundError):
            BenchmarkTrialService(session).get(trial.run.id)
        assert BenchmarkTrialService(session).get(saved.run.id).run.status == "queued"
