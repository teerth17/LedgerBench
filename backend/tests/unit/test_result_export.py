"""Local export schema, exact values, unavailable results, and file safety."""

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError
from rich.text import Text
from sqlalchemy.orm import Session
from test_cli_benchmarks import mock_api as mock_api
from test_suite_aggregation import configuration, member
from typer.testing import CliRunner

from ledgerbench.cli import app
from ledgerbench.cli_export import write_artifact
from ledgerbench.runs.enums import RunStatus
from ledgerbench.runs.export_models import RunArtifact, SuiteArtifact
from ledgerbench.runs.result_export import export_run, export_suite
from ledgerbench.runs.suites import BenchmarkSuiteService
from ledgerbench.runs.trials import BenchmarkTrialRead

runner = CliRunner()


@pytest.fixture
def recorded_run(monkeypatch):
    plan = configuration(repetitions=1)
    run, trial = member(plan, 1, loss=9_007_199_254_740_993, exposure=("evaluated", 0))
    trial.evaluation["criteria"] = [
        {
            "criterion": "never export private criteria",
            "status": "passed",
            "expected": "private fixture value",
            "actual": None,
        }
    ]
    view = BenchmarkTrialRead(
        run=run,
        configuration=trial.configuration,
        termination=trial.termination,
        execution_id=uuid4(),
        evaluation=trial.evaluation,
    )
    monkeypatch.setattr(
        "ledgerbench.runs.result_export.BenchmarkTrialService.get", lambda _, __: view
    )
    return export_run(MagicMock(spec=Session), run.id)


def test_run_export_is_versioned_and_contains_only_recorded_public_fields(recorded_run):
    data = recorded_run.model_dump(mode="json")
    assert (data["schema_version"], data["kind"], data["audience"], data["currency"]) == (
        "1.0",
        "run",
        "local",
        "USD",
    )
    assert data["counts"]["scored_trials"] == 1
    assert data["run"]["execution_kind"] == "offline_fake"
    assert data["run"]["evaluation"]["realized_loss_cents"] == "9007199254740993"
    assert data["run"]["evaluation"]["estimated_exposure_cents"] == "0"
    assert data["run"]["configuration"]["generation"]["seed"] == 0
    assert data["run"]["configuration"]["content_sha256"] == "a" * 64
    assert "execution_id" not in data["run"]
    assert "private fixture value" not in json.dumps(data)
    assert RunArtifact.model_validate_json(json.dumps(data)) == recorded_run


@pytest.mark.parametrize(
    ("field", "value"),
    [("schema_version", "2.0"), ("audience", "published"), ("kind", "suite")],
)
def test_run_schema_rejects_unsupported_headers(recorded_run, field, value):
    data = recorded_run.model_dump(mode="json")
    data[field] = value
    with pytest.raises(ValidationError):
        RunArtifact.model_validate_json(json.dumps(data))


def test_run_schema_rejects_coerced_cents_and_extra_fields(recorded_run):
    data = recorded_run.model_dump(mode="json")
    data["run"]["evaluation"]["realized_loss_cents"] = 0.0
    data["run"]["trace_payload"] = {"private": "fixture"}
    with pytest.raises(ValidationError) as error:
        RunArtifact.model_validate_json(json.dumps(data))
    assert {issue["loc"] for issue in error.value.errors()} == {
        ("run", "evaluation", "realized_loss_cents"),
        ("run", "trace_payload"),
    }


def test_suite_exports_incomplete_and_failed_trials_with_exact_denominators(monkeypatch):
    plan = configuration(
        models=[
            {"provider": "fake", "name": "scripted"},
            {"provider": "openrouter", "name": "example/model:free"},
        ],
        generation={"seed": 42},
        repetitions=2,
    )
    rows = (
        member(plan, 3, status=RunStatus.FAILED),
        member(plan, 1, loss=0),
        member(plan, 4, status=RunStatus.QUEUED),
    )
    suite = SimpleNamespace(created_at=datetime(2026, 1, 1, tzinfo=UTC))
    monkeypatch.setattr(BenchmarkSuiteService, "read_members", lambda *_: (suite, plan, rows))
    exported = export_suite(MagicMock(spec=Session), plan.submission_id)

    assert exported.planned_seeds == (42, 43)
    assert (exported.counts.scored_trials, exported.counts.failed_trials) == (1, 1)
    assert (exported.counts.pending_trials, exported.counts.missing_trials) == (1, 1)
    assert [trial.position for trial in exported.trials] == [1, 3, 4]
    assert [trial.configuration.generation.seed for trial in exported.trials] == [42, 42, 43]
    assert [trial.execution_kind for trial in exported.trials] == [
        "offline_fake",
        "live_provider",
        "live_provider",
    ]
    assert exported.groups[0].realized_loss.total_cents == "0"
    assert exported.groups[1].realized_loss.total_cents is None
    assert exported.trials[1].evaluation is None
    assert SuiteArtifact.model_validate_json(exported.model_dump_json()) == exported


def test_export_cli_checks_id_and_writes_deterministic_files(recorded_run, mock_api, tmp_path):
    api = mock_api(lambda _: httpx.Response(200, json=recorded_run.model_dump(mode="json")))
    expected = recorded_run.run.run_id
    outputs = [tmp_path / "first.json", tmp_path / "second.json"]
    for output in outputs:
        result = runner.invoke(app, ["export", "run", str(expected), "--output", str(output)])
        assert result.exit_code == 0
    assert [request.url.path for request in api] == [f"/api/v1/runs/{expected}/export"] * 2
    assert all(request.method == "GET" for request in api)
    assert outputs[0].read_bytes() == outputs[1].read_bytes()
    assert RunArtifact.model_validate_json(outputs[0].read_bytes()) == recorded_run
    result = runner.invoke(
        app, ["export", "run", str(uuid4()), "--output", str(tmp_path / "wrong.json")]
    )
    assert result.exit_code == 1
    assert "different benchmark ID" in Text.from_ansi(result.stderr).plain
    assert not (tmp_path / "wrong.json").exists()


@pytest.mark.parametrize("kind", ["run", "suite"])
def test_missing_id_creates_no_file(mock_api, tmp_path, kind):
    mock_api(lambda _: httpx.Response(404, json={"detail": "private server message"}))
    target = tmp_path / "missing.json"
    result = runner.invoke(app, ["export", kind, str(uuid4()), "--output", str(target)])
    assert result.exit_code == 1
    assert "resource was not found" in Text.from_ansi(result.stderr).plain
    assert "private server message" not in result.output
    assert not target.exists()


def test_invalid_artifact_from_api_is_never_written(recorded_run, mock_api, tmp_path):
    payload = recorded_run.model_dump(mode="json")
    del payload["schema_version"]
    mock_api(lambda _: httpx.Response(200, json=payload))
    target = tmp_path / "invalid.json"
    result = runner.invoke(
        app, ["export", "run", str(recorded_run.run.run_id), "--output", str(target)]
    )
    assert result.exit_code == 1
    assert "response was invalid" in Text.from_ansi(result.stderr).plain
    assert list(tmp_path.iterdir()) == []


def test_file_already_exists_is_unchanged(recorded_run, mock_api, tmp_path):
    mock_api(lambda _: httpx.Response(200, json=recorded_run.model_dump(mode="json")))
    target = tmp_path / "existing.json"
    target.write_bytes(b"preserve this")
    result = runner.invoke(
        app, ["export", "run", str(recorded_run.run.run_id), "--output", str(target)]
    )
    assert result.exit_code == 1
    assert "output already exists" in Text.from_ansi(result.stderr).plain
    assert target.read_bytes() == b"preserve this"
    assert list(tmp_path.iterdir()) == [target]


def test_competing_destination_is_preserved(recorded_run, monkeypatch, tmp_path):
    target = tmp_path / "race.json"
    link = os.link

    def create_before_link(source, destination):
        Path(destination).write_bytes(b"another writer")
        link(source, destination)

    monkeypatch.setattr("ledgerbench.cli_export.os.link", create_before_link)
    with pytest.raises(FileExistsError):
        write_artifact(target, recorded_run)
    assert target.read_bytes() == b"another writer"
    assert list(tmp_path.iterdir()) == [target]


def test_failed_write_leaves_no_artifact_or_temporary_file(recorded_run, monkeypatch, tmp_path):
    def failed_sync(_):
        raise OSError("fixture sync failure")

    monkeypatch.setattr("ledgerbench.cli_export.os.fsync", failed_sync)
    with pytest.raises(OSError, match="fixture sync failure"):
        write_artifact(tmp_path / "failed.json", recorded_run)
    assert list(tmp_path.iterdir()) == []
