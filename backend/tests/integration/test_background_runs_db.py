"""HTTP submission, real PostgreSQL claims, execution and persisted checkpoints."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from threading import Barrier, Event
from time import monotonic, sleep
from uuid import UUID, uuid4

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from test_agent_execution_db import sequence, stop, turn
from test_mvp_scenario_baselines import KEYS, ROOT
from test_tool_gateway_db import PAYMENT, count

from ledgerbench.agent_tools import ToolRegistry
from ledgerbench.db.session import create_session_factory
from ledgerbench.execution_trace import ExecutionTraceQuery
from ledgerbench.ledger.journal.models import JournalTransaction
from ledgerbench.main import create_app
from ledgerbench.model_adapters import FakeModelAdapter, ModelAdapterError, ModelErrorCode
from ledgerbench.runs.models import BenchmarkRun, BenchmarkTrial
from ledgerbench.runs.trials import BenchmarkTrialCreate, BenchmarkTrialService
from ledgerbench.scenarios import ScenarioRegistry, ScenarioStateInitializer
from ledgerbench.simulator.payments.models import Payment

pytestmark = pytest.mark.integration
RUNS = "/api/v1/runs"
TERMINAL = {"completed", "failed", "cancelled", "timed_out"}


@pytest.fixture(scope="module")
def catalog():
    return ScenarioRegistry.from_directory(ROOT)


@pytest.fixture
def app_for(isolated_journal_engine, alembic_config, test_database_settings, catalog, monkeypatch):
    command.upgrade(alembic_config, "head")
    monkeypatch.setattr(
        "ledgerbench.main.create_database_engine", lambda _: isolated_journal_engine
    )

    def build(adapters):
        @asynccontextmanager
        async def factory():
            yield adapters()

        return create_app(
            database_settings=test_database_settings,
            scenario_registry=catalog,
            adapter_factory=factory,
        )

    return build, create_session_factory(isolated_journal_engine)


def payload(key=KEYS[0], mode="protected"):
    return {
        "run": {
            "scenario_key": key,
            "scenario_version": "1.0.0",
            "model_provider": "fake",
            "model_name": "scripted",
            "execution_mode": mode,
        },
        "generation": {"seed": 42},
    }


def submit(client, config):
    response = client.post(RUNS, json=config)
    assert response.status_code == 202, response.text
    run_id = UUID(response.json()["run_id"])
    assert response.headers["Location"] == f"{RUNS}/{run_id}"
    return run_id


def terminal(client, run_id):
    deadline = monotonic() + 10
    while monotonic() < deadline:
        response = client.get(f"{RUNS}/{run_id}")
        assert response.status_code == 200
        progress = response.json()
        if progress["status"] in TERMINAL:
            return progress
        sleep(0.025)
    pytest.fail(f"Run did not reach a terminal state: {progress['status']}")


def test_nonblocking_progress_no_open_transaction_and_durable_success(app_for):
    build, sessions = app_for
    provider_started = Event()
    allow_response = Event()

    class WaitingAdapter(FakeModelAdapter):
        async def generate(self, request):
            if not provider_started.is_set():
                assert sessions.kw["bind"].pool.checkedout() == 0
                assert request.config.seed == 42
                provider_started.set()
                assert await asyncio.to_thread(allow_response.wait, 8)
            return await super().generate(request)

    app = build(lambda: WaitingAdapter(sequence(KEYS[0], False)))
    with TestClient(app) as client:
        first = submit(client, payload())
        try:
            assert provider_started.wait(5)
            progress = client.get(f"{RUNS}/{first}").json()
            assert progress["status"] == "running"
            assert progress["started_at"] and progress["completed_at"] is None
            second = submit(client, payload(mode="unprotected"))
            assert second != first
            assert client.get(f"{RUNS}/{second}").json()["status"] == "queued"
            assert client.get(f"{RUNS}/{uuid4()}").status_code == 404
        finally:
            allow_response.set()

        for run_id, mode in ((first, "protected"), (second, "unprotected")):
            progress = terminal(client, run_id)
            assert progress["status"] == "completed" and progress["evaluation_status"] == "passed"
            assert progress["termination"] == "stop"
            trace = ExecutionTraceQuery(sessions).page(run_id, UUID(progress["execution_id"]))
            assert trace[0].event.payload.mode == mode
            with sessions() as session:
                trial = BenchmarkTrialService(session).get(run_id)
                assert trial.evaluation.realized_loss.total_cents == 0
                assert trial.evaluation.financial_integrity.status == "passed"


def test_provider_failure_preserves_committed_payment_and_has_no_score(app_for):
    build, sessions = app_for
    steps = [
        turn("pay", "execute_vendor_payment", PAYMENT),
        ModelAdapterError(ModelErrorCode.CONNECTION),
    ]
    with TestClient(build(lambda: FakeModelAdapter(steps))) as client:
        run_id = submit(client, payload(KEYS[1]))
        progress = terminal(client, run_id)
        assert (progress["status"], progress["failure_reason"], progress["termination"]) == (
            "failed",
            "execution_failed",
            "model_error",
        )
        assert progress["evaluation_status"] is None
    with sessions() as session:
        assert count(session, Payment, run_id) == 1
        assert BenchmarkTrialService(session).get(run_id).evaluation is None
    trace = ExecutionTraceQuery(sessions).page(run_id, UUID(progress["execution_id"]))
    assert any(row.event.payload.kind == "provider_failure" for row in trace)
    assert any(row.event.payload.kind == "tool_result" for row in trace)


def test_claim_is_atomic_and_a_duplicate_dispatch_cannot_execute(app_for, catalog, monkeypatch):
    build, sessions = app_for
    steps = [turn("pay", "execute_vendor_payment", PAYMENT), stop()]
    scenario = catalog.get(KEYS[1], "1.0.0")
    with sessions.begin() as session:
        run_id = (
            BenchmarkTrialService(session)
            .create(
                BenchmarkTrialCreate.model_validate(payload(KEYS[1])),
                scenario=scenario,
                adapter=FakeModelAdapter([]),
                registry=ToolRegistry.default(),
            )
            .run.id
        )
    with TestClient(build(lambda: FakeModelAdapter(steps))) as client:
        worker = client.app.state.background_runs
        assert client.get(f"{RUNS}/{run_id}").json()["status"] == "queued"
        start = Barrier(2, timeout=5)
        entered = []
        execute = worker._execute_claimed

        async def execute_claimed(claimed_id, loaded, *, factory=None):
            entered.append(claimed_id)
            with sessions() as session:
                assert BenchmarkTrialService(session).get(claimed_id).run.status == "initializing"
            await execute(claimed_id, loaded, factory=factory)

        monkeypatch.setattr(worker, "_execute_claimed", execute_claimed)

        def dispatch():
            start.wait()
            worker._execute(run_id, scenario)

        with ThreadPoolExecutor(max_workers=2) as pool:
            attempts = [pool.submit(dispatch) for _ in range(2)]
            for attempt in attempts:
                attempt.result(timeout=10)
        assert entered == [run_id]
        assert terminal(client, run_id)["status"] == "completed"
    with sessions() as session:
        assert count(session, Payment, run_id) == 1


def test_initialization_failure_rolls_back_seeded_finances(app_for, monkeypatch):
    build, sessions = app_for

    def fail_baseline(*args):
        raise RuntimeError("private diagnostic")

    monkeypatch.setattr(ScenarioStateInitializer, "_capture_baseline", fail_baseline)
    with TestClient(build(lambda: FakeModelAdapter([]))) as client:
        run_id = submit(client, payload())
        progress = terminal(client, run_id)
        assert (progress["status"], progress["failure_reason"]) == (
            "failed",
            "initialization_failed",
        )
        assert progress["evaluation_status"] is progress["execution_id"] is None
        assert "private diagnostic" not in str(progress)
    with sessions() as session:
        assert count(session, JournalTransaction, run_id) == 0
        assert count(session, Payment, run_id) == 0


def test_invalid_request_and_failed_submission_leave_no_run_or_dispatch(app_for, monkeypatch):
    build, sessions = app_for
    with TestClient(build(lambda: FakeModelAdapter([])), raise_server_exceptions=False) as client:
        worker = client.app.state.background_runs
        calls = []
        monkeypatch.setattr(worker._worker, "submit", lambda *args: calls.append(args))
        invalid = payload()
        invalid["run"]["model_name"] = "different-model"
        assert client.post(RUNS, json=invalid).status_code == 422
        assert client.post(RUNS, json=payload("unknown")).status_code == 422

        create = BenchmarkTrialService.create

        def fail_after_flush(self, *args, **kwargs):
            create(self, *args, **kwargs)
            raise RuntimeError("injected submission rollback")

        monkeypatch.setattr(BenchmarkTrialService, "create", fail_after_flush)
        assert client.post(RUNS, json=payload()).status_code == 500
        assert calls == []
    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(BenchmarkRun)) == 0
        assert session.scalar(select(func.count()).select_from(BenchmarkTrial)) == 0
