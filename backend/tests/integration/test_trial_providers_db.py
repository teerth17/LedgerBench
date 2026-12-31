"""Exact provider selection for submitted runs and mixed-provider suites."""

import json
from contextlib import asynccontextmanager
from uuid import UUID, uuid4

import httpx
import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from test_agent_execution_db import sequence
from test_background_runs_db import RUNS, payload, submit, terminal
from test_benchmark_suites_db import SUITES, finished
from test_mvp_scenario_baselines import KEYS, ROOT

from ledgerbench.db.session import create_session_factory
from ledgerbench.execution_trace import ExecutionTraceQuery
from ledgerbench.main import create_app
from ledgerbench.model_adapters import (
    FakeModelAdapter,
    ModelAdapterError,
    ModelErrorCode,
    ModelIdentity,
    ModelProviderRegistry,
    OpenRouterModelAdapter,
    OpenRouterSettings,
)
from ledgerbench.runs.models import BenchmarkRun, BenchmarkSuite, BenchmarkTrial
from ledgerbench.runs.trials import BenchmarkTrialService
from ledgerbench.scenarios import ScenarioRegistry

pytestmark = pytest.mark.integration
MODEL = "example/shared:free"
KEY = "synthetic-credential-for-transport"


@pytest.fixture
def app_for(isolated_journal_engine, alembic_config, test_database_settings, monkeypatch):
    command.upgrade(alembic_config, "head")
    monkeypatch.setattr(
        "ledgerbench.main.create_database_engine", lambda _: isolated_journal_engine
    )
    catalog = ScenarioRegistry.from_directory(ROOT)

    def build(providers=None):
        return create_app(
            database_settings=test_database_settings,
            scenario_registry=catalog,
            provider_registry=providers,
        )

    return build, create_session_factory(isolated_journal_engine)


def fake_model(model):
    identity = ModelIdentity(adapter="fake", adapter_version="1.0", model=model)
    steps = [step.model_copy(update={"resolved_model": model}) for step in sequence(KEYS[0], False)]
    return FakeModelAdapter(steps, identity=identity)


def test_registry_routes_single_run_to_selected_adapter_without_openrouter(app_for, monkeypatch):
    build, sessions = app_for
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    opened = []

    @asynccontextmanager
    async def fake(model):
        opened.append(model)
        yield fake_model(model)

    def unexpected_openrouter(model):
        pytest.fail("A fake trial must not initialize OpenRouter")

    providers = ModelProviderRegistry({"openrouter": unexpected_openrouter, "fake": fake})
    request = payload()
    request["run"]["model_name"] = MODEL
    with TestClient(build(providers)) as client:
        run_id = submit(client, request)
        result = terminal(client, run_id)
        assert result["status"] == "completed" and result["evaluation_status"] == "passed"
        assert result["model"] == {"adapter": "fake", "adapter_version": "1.0", "model": MODEL}
    assert opened == [MODEL, MODEL]
    with sessions() as session:
        persisted = BenchmarkTrialService(session).get(run_id)
        assert persisted.run.model_provider == "fake" and persisted.run.model_name == MODEL
        assert persisted.configuration.model.model == MODEL


def test_runner_options_and_default_offline_trial(app_for, monkeypatch):
    build, sessions = app_for
    monkeypatch.setitem(OpenRouterSettings.model_config, "env_file", None)
    monkeypatch.setenv("OPENROUTER_API_KEY", KEY)
    monkeypatch.setenv("OPENROUTER_MODEL", MODEL)

    def unexpected_openrouter(model):
        pytest.fail("Listing run options and running the default fake must be offline")

    monkeypatch.setattr(OpenRouterModelAdapter, "for_model", unexpected_openrouter)
    with TestClient(build()) as client:
        response = client.get(f"{RUNS}/options")
        assert response.status_code == 200
        assert KEY not in response.text
        assert response.json() == {
            "providers": [
                {"provider": "fake", "models": ["scripted"], "live_inference": False},
                {"provider": "openrouter", "models": [MODEL], "live_inference": True},
            ],
            "execution_modes": ["protected", "unprotected"],
        }
        run_id = submit(client, payload())
        result = terminal(client, run_id)
        assert result["status"] == "completed" and result["realized_loss_cents"] == "0"
        assert result["run_id"] == str(run_id)
        assert result["scenario_key"] == KEYS[0] and result["scenario_version"] == "1.0.0"
        assert result["execution_mode"] == "protected" and result["seed"] == 42
        assert result["model"] == {"adapter": "fake", "adapter_version": "1.0", "model": "scripted"}
        assert client.get(f"{RUNS}/{uuid4()}").status_code == 404
    with sessions() as session:
        trial = BenchmarkTrialService(session).get(run_id)
        assert trial.evaluation.realized_loss.total_cents == 0


def test_mixed_provider_suite_keeps_identity_and_isolates_authentication_failure(app_for, caplog):
    build, sessions = app_for
    wire_models = []
    fake_calls = []

    def deny(request):
        assert request.url.host == "openrouter.ai"
        assert request.headers["Authorization"] == f"Bearer {KEY}"
        wire_models.append(json.loads(request.content)["model"])
        return httpx.Response(401, json={"error": {"message": f"raw provider diagnostic {KEY}"}})

    def openrouter(model):
        return OpenRouterModelAdapter(
            OpenRouterSettings(model=model, api_key=KEY, _env_file=None),
            transport=httpx.MockTransport(deny),
        )

    @asynccontextmanager
    async def fake(model):
        adapter = fake_model(model)
        yield adapter
        fake_calls.extend(adapter.requests)

    request = {
        "submission_id": str(uuid4()),
        "scenarios": [{"key": KEYS[0], "version": "1.0.0"}],
        "models": [{"provider": name, "name": MODEL} for name in ("openrouter", "fake")],
        "execution_modes": ["protected"],
        "repetitions": 1,
        "generation": {"seed": 11},
    }
    with TestClient(
        build(ModelProviderRegistry({"openrouter": openrouter, "fake": fake}))
    ) as client:
        submitted = client.post(SUITES, json=request)
        assert submitted.status_code == 202, submitted.text
        result = finished(client, submitted.json()["suite_id"])
    failed, completed = result["trials"]
    assert failed["run"]["status"] == "failed"
    assert failed["termination"] == "model_error"
    assert failed["evaluation_status"] is failed["realized_loss_cents"] is None
    assert completed["run"]["status"] == "completed"
    assert completed["realized_loss_cents"] == 0
    assert completed["evaluation_status"] == "passed"
    assert [trial["configuration"]["model"]["adapter"] for trial in result["trials"]] == [
        "openrouter",
        "fake",
    ]
    assert {trial["configuration"]["model"]["model"] for trial in result["trials"]} == {MODEL}
    assert wire_models == [MODEL] and len(fake_calls) == 3

    query = ExecutionTraceQuery(sessions)
    for row, provider in ((failed, "openrouter"), (completed, "fake")):
        run_id = UUID(row["run"]["id"])
        trace = query.page(run_id, UUID(row["execution_id"]))
        with sessions() as session:
            trial = BenchmarkTrialService(session).get(run_id)
            assert trial.configuration.model.adapter == trial.run.model_provider == provider
            assert trial.run.model_name == MODEL
            assert KEY not in trial.model_dump_json()
        assert KEY not in repr(trace)
        if provider == "openrouter":
            (failure,) = [
                record.event.payload
                for record in trace
                if record.event.payload.kind == "provider_failure"
            ]
            assert failure.code == "authentication"
    assert KEY not in str(result) and KEY not in caplog.text


def test_unsupported_provider_invalid_model_and_missing_credentials_reject_before_persistence(
    app_for, monkeypatch
):
    build, sessions = app_for
    monkeypatch.setitem(OpenRouterSettings.model_config, "env_file", None)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    request = payload()
    request["run"]["model_name"] = MODEL

    with TestClient(build()) as client:
        request["run"]["model_provider"] = "unknown"
        unsupported = client.post(RUNS, json=request)
        assert unsupported.status_code == 422 and "Unsupported model provider" in unsupported.text
        request["run"]["model_provider"] = "fake"
        wrong_script = client.post(RUNS, json=request)
        assert wrong_script.status_code == 422 and "Invalid model" in wrong_script.text
        request["run"]["model_provider"] = "openrouter"
        missing = client.post(RUNS, json=request)
        assert missing.status_code == 503 and "credentials" in missing.text

        monkeypatch.setenv("OPENROUTER_API_KEY", KEY)
        request["run"]["model_name"] = "openrouter/auto"
        invalid = client.post(RUNS, json=request)
        assert invalid.status_code == 422 and "Invalid model" in invalid.text
        assert KEY not in invalid.text

        omitted = {
            "submission_id": str(uuid4()),
            "scenarios": [{"key": KEYS[0], "version": "1.0.0"}],
            "models": [{"provider": "unknown", "name": MODEL}],
            "execution_modes": ["protected"],
            "repetitions": 1,
        }
        response = client.post(SUITES, json=omitted)
        assert response.status_code == 422 and "Unsupported model provider" in response.text
    with sessions() as session:
        for table in (BenchmarkSuite, BenchmarkRun, BenchmarkTrial):
            assert session.scalar(select(func.count()).select_from(table)) == 0


def test_credentials_lost_after_submission_record_safe_initialization_failure(app_for, caplog):
    build, sessions = app_for
    opened = []

    @asynccontextmanager
    async def factory(model):
        opened.append(model)
        if len(opened) == 2:
            failure = ModelAdapterError(ModelErrorCode.AUTHENTICATION)
            failure.args = (f"private authentication diagnostic {KEY}",)
            raise failure
        yield fake_model(model)

    request = payload()
    request["run"]["model_name"] = MODEL
    with TestClient(build(ModelProviderRegistry({"fake": factory}))) as client:
        run_id = submit(client, request)
        result = terminal(client, run_id)
        assert (result["status"], result["failure_reason"]) == ("failed", "initialization_failed")
        assert result["evaluation_status"] is result["execution_id"] is None
        assert result["model"]["adapter"] == "fake"
    assert opened == [MODEL, MODEL]
    assert "authentication" in caplog.text and KEY not in caplog.text
    with sessions() as session:
        assert KEY not in BenchmarkTrialService(session).get(run_id).model_dump_json()
