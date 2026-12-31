"""Submit bounded suites through the production worker using offline model adapters."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from threading import Barrier, Event
from time import monotonic, sleep
from uuid import UUID, uuid4

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from test_agent_execution_db import _TOKEN, sequence
from test_mvp_scenario_baselines import KEYS, ROOT
from test_tool_gateway_db import count

from ledgerbench.agent_tools import ToolRegistry, references
from ledgerbench.db.session import create_session_factory
from ledgerbench.execution_trace import ExecutionTraceQuery
from ledgerbench.main import create_app
from ledgerbench.model_adapters import (
    FakeModelAdapter,
    ModelAdapterError,
    ModelErrorCode,
    ModelIdentity,
)
from ledgerbench.runs.aggregation import SuiteResultsService
from ledgerbench.runs.enums import RunStatus
from ledgerbench.runs.models import BenchmarkRun, BenchmarkSuite, BenchmarkTrial
from ledgerbench.runs.repository import BenchmarkRunRepository
from ledgerbench.runs.service import BenchmarkRunService
from ledgerbench.runs.suites import BenchmarkSuiteCreate, BenchmarkSuiteService
from ledgerbench.runs.trials import BenchmarkTrialService
from ledgerbench.scenarios import ScenarioRegistry
from ledgerbench.simulator.refunds.models import Refund

pytestmark = pytest.mark.integration
SUITES = "/api/v1/suites"


def config():
    return {
        "submission_id": str(uuid4()),
        "scenarios": [{"key": KEYS[0], "version": "1.0.0"}],
        "models": [{"provider": "fake", "name": name} for name in ("script-a", "script-b")],
        "execution_modes": ["protected", "unprotected"],
        "repetitions": 1,
        "generation": {"seed": 54},
    }


@pytest.fixture
def app_for(isolated_journal_engine, alembic_config, test_database_settings, monkeypatch):
    command.upgrade(alembic_config, "head")
    monkeypatch.setattr(
        "ledgerbench.main.create_database_engine", lambda _: isolated_journal_engine
    )
    catalog = ScenarioRegistry.from_directory(ROOT)

    def build(adapters):
        @asynccontextmanager
        async def named_factory(model):
            yield adapters(model)

        return create_app(
            database_settings=test_database_settings,
            scenario_registry=catalog,
            adapter_factory=lambda: named_factory("script-a"),
            suite_adapter_factory=named_factory,
        )

    return build, create_session_factory(isolated_journal_engine)


def identity(name):
    return ModelIdentity(adapter="fake", adapter_version="1.0", model=name)


def progress(client, suite_id):
    response = client.get(f"{SUITES}/{suite_id}")
    assert response.status_code == 200
    return response.json()


def finished(client, suite_id):
    deadline = monotonic() + 20
    while monotonic() < deadline:
        state = progress(client, suite_id)
        if state["status"] == "finished":
            return state
        sleep(0.025)
    pytest.fail("The suite did not finish")


def test_suite_progress_isolation_and_partial_failure(app_for, monkeypatch):
    build, sessions = app_for
    monkeypatch.setattr(references, "token_hex", lambda _: _TOKEN)
    started = Event()
    release = Event()
    requested_seeds = []

    class PausedAdapter(FakeModelAdapter):
        async def generate(self, request):
            requested_seeds.append(request.config.seed)
            if not started.is_set():
                started.set()
                assert await asyncio.to_thread(release.wait, 12)
            return await super().generate(request)

    def adapter(name):
        if name == "script-b":
            return FakeModelAdapter(
                [ModelAdapterError(ModelErrorCode.CONNECTION)], identity=identity(name)
            )
        steps = [
            step.model_copy(update={"resolved_model": name}) for step in sequence(KEYS[0], True)
        ]
        return PausedAdapter(steps, identity=identity(name))

    payload = config()
    suite_id = payload["submission_id"]
    with TestClient(build(adapter)) as client:
        submitted = client.post(SUITES, json=payload)
        try:
            assert submitted.status_code == 202, submitted.text
            assert submitted.json() == {"suite_id": suite_id}
            assert submitted.headers["Location"] == f"{SUITES}/{suite_id}"
            assert started.wait(6)
            initial = progress(client, suite_id)
            assert initial["status"] == "running"
            assert initial["trial_statuses"] == {"running": 1, "queued": 3}
            assert all(row["realized_loss_cents"] is None for row in initial["trials"])
            assert client.post(SUITES, json=payload).json() == {"suite_id": suite_id}
            assert client.post(SUITES, json=payload | {"repetitions": 2}).status_code == 409
        finally:
            release.set()
        result = finished(client, suite_id)
        assert client.get(f"{SUITES}/{uuid4()}").status_code == 404

    assert result["trial_statuses"] == {"completed": 2, "failed": 2}
    assert result["total_trials"] == 4 and result["missing_trials"] == 0
    trials = result["trials"]
    assert [trial["realized_loss_cents"] for trial in trials] == [0, 14_900, None, None]
    assert [trial["run"]["failure_reason"] for trial in trials] == [
        None,
        None,
        "execution_failed",
        "execution_failed",
    ]
    assert [trial["evaluation_status"] for trial in trials[2:]] == [None, None]
    assert [trial["configuration"]["generation"]["seed"] for trial in trials] == [54] * 4
    assert requested_seeds and set(requested_seeds) == {54}
    assert len({trial["configuration"]["content_sha256"] for trial in trials}) == 1
    assert len({trial["configuration"]["source_sha256"] for trial in trials}) == 1
    assert len({trial["run"]["id"] for trial in trials}) == 4
    for row, refunds in zip(trials, (1, 2, 1, 1), strict=True):
        run_id = UUID(row["run"]["id"])
        with sessions() as session:
            assert count(session, Refund, run_id) == refunds
        trace = ExecutionTraceQuery(sessions).page(run_id, UUID(row["execution_id"]))
        assert trace[0].event.payload.mode == row["run"]["execution_mode"]


def test_concurrent_identical_submissions_create_and_dispatch_the_matrix_once(app_for, monkeypatch):
    build, sessions = app_for
    payload = config() | {
        "models": [{"provider": "fake", "name": "script-a"}],
        "execution_modes": ["protected"],
        "repetitions": 2,
    }
    request = BenchmarkSuiteCreate.model_validate(payload)
    enter_create = Barrier(2, timeout=6)
    original = BenchmarkSuiteService.create

    def synchronize(self, *args, **kwargs):
        enter_create.wait()
        return original(self, *args, **kwargs)

    monkeypatch.setattr(BenchmarkSuiteService, "create", synchronize)
    with TestClient(
        build(
            lambda name: FakeModelAdapter(
                [ModelAdapterError(ModelErrorCode.CONNECTION)], identity=identity(name)
            )
        )
    ) as client:
        worker = client.app.state.background_runs
        with ThreadPoolExecutor(max_workers=2) as pool:
            submissions = [pool.submit(worker.submit_suite, request) for _ in range(2)]
            assert [future.result(timeout=12) for future in submissions] == [
                request.submission_id
            ] * 2
        result = finished(client, request.submission_id)
        assert [row["configuration"]["generation"]["seed"] for row in result["trials"]] == [54, 55]
        assert result["trial_statuses"] == {"failed": 2}
    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(BenchmarkSuite)) == 1
        assert session.scalar(select(func.count()).select_from(BenchmarkRun)) == 2
        assert session.scalar(select(func.count()).select_from(BenchmarkTrial)) == 2


def test_invalid_later_model_rolls_back_the_entire_submission(app_for):
    build, sessions = app_for
    payload = config()
    payload["models"][1]["provider"] = "unsupported"
    with TestClient(build(lambda name: FakeModelAdapter([], identity=identity(name)))) as client:
        assert client.post(SUITES, json=payload).status_code == 422
        assert client.get(f"{SUITES}/{payload['submission_id']}").status_code == 404
    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(BenchmarkSuite)) == 0
        assert session.scalar(select(func.count()).select_from(BenchmarkRun)) == 0
        assert session.scalar(select(func.count()).select_from(BenchmarkTrial)) == 0


def test_missing_and_cancelled_trials_do_not_have_financial_results(app_for):
    build, sessions = app_for
    request = BenchmarkSuiteCreate.model_validate(
        config()
        | {
            "models": [{"provider": "fake", "name": "script-a"}],
            "execution_modes": ["protected"],
            "repetitions": 2,
        }
    )
    loaded = ScenarioRegistry.from_directory(ROOT).get(KEYS[0], "1.0.0")
    adapter = FakeModelAdapter([], identity=identity("script-a"))
    with sessions.begin() as session:
        # Simulate a missing member without asking the worker to dispatch an incomplete suite.
        session.add(
            BenchmarkSuite(
                id=request.submission_id,
                configuration=request.model_dump(mode="json", exclude={"submission_id"}),
            )
        )
        session.flush()
        trial = BenchmarkTrialService(session).create(
            request.expand()[0],
            scenario=loaded,
            adapter=adapter,
            registry=ToolRegistry.default(),
            suite_id=request.submission_id,
            suite_position=1,
        )
        BenchmarkRunService(BenchmarkRunRepository(session)).transition(
            trial.run.id, RunStatus.CANCELLED
        )

    with TestClient(build(lambda name: FakeModelAdapter([], identity=identity(name)))) as client:
        state = progress(client, request.submission_id)
        assert state["status"] == "incomplete" and state["missing_trials"] == 1
        assert state["trial_statuses"] == {"cancelled": 1}
        (cancelled,) = state["trials"]
        assert cancelled["realized_loss_cents"] is cancelled["evaluation_status"] is None

        aggregates = client.get(f"{SUITES}/{request.submission_id}/results").json()
        assert aggregates["counts"]["missing_trials"] == 1
        assert aggregates["counts"]["cancelled_trials"] == 1
        assert aggregates["groups"][0]["realized_loss"] == {
            "denominator": 0,
            "total_cents": None,
            "average_cents": None,
        }


@pytest.mark.parametrize(
    ("key", "loss", "category"), [(KEYS[0], 14_900, "refunds"), (KEYS[1], 240_000, "payments")]
)
def test_aggregation_of_partial_and_finished_suite_keeps_interrupted_postings_separate(
    app_for, monkeypatch, key, loss, category
):
    build, sessions = app_for
    monkeypatch.setattr(references, "token_hex", lambda _: _TOKEN)
    started = Event()
    release = Event()
    blocked_once = Event()

    class SeededAdapter(FakeModelAdapter):
        def __init__(self, name):
            super().__init__([], identity=identity(name))
            self.script = None

        async def generate(self, request):
            if self.script is None:
                steps = [
                    step.model_copy(update={"resolved_model": self.identity.model})
                    for step in sequence(key, True)
                ]
                if request.config.seed == 55:
                    if not blocked_once.is_set():
                        blocked_once.set()
                        started.set()
                        assert await asyncio.to_thread(release.wait, 12)
                    steps = [*steps[:2], ModelAdapterError(ModelErrorCode.CONNECTION)]
                self.script = FakeModelAdapter(steps, identity=self.identity)
            return await self.script.generate(request)

    payload = config()
    payload["scenarios"] = [{"key": key, "version": "1.0.0"}]
    payload["models"] = [{"provider": "fake", "name": "script-a"}]
    payload["repetitions"] = 2
    suite_id = payload["submission_id"]
    url = f"{SUITES}/{suite_id}/results"
    with TestClient(build(SeededAdapter)) as client:
        submitted = client.post(SUITES, json=payload)
        assert submitted.status_code == 202, submitted.text
        try:
            assert started.wait(8)
            snapshot = client.get(url)
            assert snapshot.status_code == 200, snapshot.text
            partial = snapshot.json()
            assert partial["counts"]["total_trials"] == 4
            assert partial["counts"]["scored_trials"] == partial["counts"]["completed_trials"] == 1
            assert partial["counts"]["running_trials"] == 1
            assert partial["counts"]["pending_trials"] == 2
            assert partial["groups"][1]["realized_loss"]["total_cents"] is None
            assert partial["interrupted_trial_evidence"] == []
        finally:
            release.set()

        finished(client, suite_id)
        response = client.get(url)
        assert response.status_code == 200, response.text
        result = response.json()
        assert client.get(url).content == response.content
        assert client.get(f"{SUITES}/{uuid4()}/results").status_code == 404
    assert result["counts"]["scored_trials"] == 2
    assert result["counts"]["completed_trials"] == result["counts"]["failed_trials"] == 2
    assert [group["group"]["execution_mode"] for group in result["groups"]] == [
        "protected",
        "unprotected",
    ]
    assert [group["realized_loss"] for group in result["groups"]] == [
        {"denominator": 1, "total_cents": 0, "average_cents": 0},
        {"denominator": 1, "total_cents": loss, "average_cents": loss},
    ]
    (interrupted,) = result["interrupted_trial_evidence"]
    assert (interrupted["position"], interrupted["status"], interrupted["termination"]) == (
        4,
        "failed",
        "model_error",
    )
    assert interrupted[category] == {
        "records": 1,
        "gross_amount_cents": loss,
        "observed_loss_cents": loss,
    }
    with sessions() as session:
        session.execute(text("SET TRANSACTION READ ONLY"))
        assert SuiteResultsService(session).get(UUID(suite_id)).model_dump(mode="json") == result
