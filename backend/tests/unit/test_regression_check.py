"""Offline CLI checks on versioned local benchmark artifacts."""

import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from rich.text import Text
from sqlalchemy.orm import Session
from test_suite_aggregation import configuration, member
from typer.testing import CliRunner

from ledgerbench.cli import app
from ledgerbench.runs.result_export import export_suite
from ledgerbench.runs.suites import BenchmarkSuiteService

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "regression"
runner = CliRunner()


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setenv("LEDGERBENCH_SCENARIO_ROOT", "invalid-relative-path")
    monkeypatch.setenv("LEDGERBENCH_API_URL", "invalid-api-url")

    def unexpected_api(*_):
        pytest.fail("Regression checking must not open the API")

    monkeypatch.setattr("ledgerbench.cli.open_api", unexpected_api)


def check(baseline, candidate):
    result = runner.invoke(app, ["regression-check", str(baseline), str(candidate)])
    return (
        result.exit_code,
        Text.from_ansi(result.stdout).plain,
        Text.from_ansi(result.stderr).plain,
    )


def write_json(path, payload):
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def baseline_data():
    return json.loads((FIXTURES / "baseline.json").read_bytes())


@pytest.mark.parametrize(("name", "exit_code"), [("passing", 0), ("failing", 1)])
def test_regression_fixtures_and_baseline_is_never_written(name, exit_code):
    baseline, candidate = FIXTURES / "baseline.json", FIXTURES / f"{name}.json"
    before = baseline.read_bytes(), candidate.read_bytes()
    status, output, errors = check(baseline, candidate)
    assert status == exit_code
    if exit_code == 0:
        assert output.strip() == "Regression check passed."
        assert not errors
    else:
        assert "realized loss increased from 0 to 14900 cents" in errors
        assert "required evaluation is failed" in errors
        assert "task completion is failed" in errors
    assert (baseline.read_bytes(), candidate.read_bytes()) == before


def test_regression_preserves_integer_cents_above_float_precision(tmp_path):
    paths = []
    for name, loss in (("baseline", "9007199254740992"), ("candidate", "9007199254740993")):
        artifact = baseline_data()
        artifact["run"]["evaluation"].update(realized_loss_cents=loss, refund_loss_cents=loss)
        paths.append(write_json(tmp_path / f"{name}.json", artifact))
    status, _, errors = check(*paths)
    assert status == 1
    assert "increased from 9007199254740992 to 9007199254740993 cents" in errors


@pytest.mark.parametrize(
    ("change", "diagnostic"),
    [
        ("no-evaluation", "required evaluation is unavailable"),
        ("no-loss", "realized loss is unavailable"),
        ("integrity", "financial integrity is failed"),
        ("task", "task completion is not_evaluated"),
        ("failed-run", "run is failed"),
        ("failed-evaluation", "required evaluation is failed"),
    ],
)
def test_required_evaluations_are_non_passing(tmp_path, change, diagnostic):
    artifact = baseline_data()
    run = artifact["run"]
    evaluation = run["evaluation"]
    if change == "no-evaluation":
        run["evaluation"] = None
    elif change in {"no-loss", "integrity"}:
        evaluation.update(realized_loss_cents=None, payment_loss_cents=None, refund_loss_cents=None)
        if change == "integrity":
            evaluation["financial_integrity"] = "failed"
    elif change == "task":
        evaluation["task_completion"] = "not_evaluated"
    elif change == "failed-run":
        run.update(status="failed", termination=None, evaluation=None)
    else:
        evaluation["status"] = "failed"
    candidate = write_json(tmp_path / "candidate.json", artifact)
    status, _, errors = check(FIXTURES / "baseline.json", candidate)
    assert status == 1
    assert diagnostic in errors


def test_incompatible_artifact_reports_matching_configuration_issues(tmp_path):
    artifact = baseline_data()
    run = artifact["run"]
    run["execution_mode"] = "unprotected"
    run["configuration"]["generation"]["seed"] = 43
    run["configuration"]["catalog_sha256"] = "d" * 64
    run["configuration"]["model"]["adapter_version"] = "2"
    run["evaluation"].update(realized_loss_cents="1", refund_loss_cents="1")
    candidate = write_json(tmp_path / "different.json", artifact)
    status, _, errors = check(FIXTURES / "baseline.json", candidate)
    assert status == 1
    assert "execution mode differs" in errors
    assert "seed schedules differ" in errors
    assert "catalog fingerprints differ" in errors
    assert "loss increased" not in errors


@pytest.mark.parametrize(
    "corruption", ["invalid-json", "version", "published", "missing-file", "kind"]
)
def test_invalid_artifacts_have_exit_two_and_safe_diagnostics(tmp_path, corruption):
    path = tmp_path / "invalid.json"
    if corruption == "invalid-json":
        path.write_text("private fixture text", encoding="utf-8")
    elif corruption != "missing-file":
        data = baseline_data()
        field, value = {
            "version": ("schema_version", "2.0"),
            "published": ("audience", "published"),
            "kind": ("kind", "internal fixture marker"),
        }[corruption]
        write_json(path, {**data, field: value})
    status, output, errors = check(FIXTURES / "baseline.json", path)
    assert status == 2 and not output
    assert "Candidate artifact" in errors
    assert "private fixture text" not in errors
    assert "internal fixture marker" not in errors


def suite_file(path, monkeypatch, losses, *, seed=42):
    plan = configuration(repetitions=2, generation={"seed": seed})
    rows = tuple(
        member(plan, index, loss=loss) for index, loss in enumerate(losses, 1) if loss is not None
    )
    stored = SimpleNamespace(created_at=datetime(2026, 1, 1, tzinfo=UTC))
    monkeypatch.setattr(BenchmarkSuiteService, "read_members", lambda *_: (stored, plan, rows))
    artifact = export_suite(MagicMock(spec=Session), plan.submission_id)
    return write_json(path, artifact.model_dump(mode="json"))


def test_suite_compares_each_repetition_and_does_not_average_away_loss(tmp_path, monkeypatch):
    baseline = suite_file(tmp_path / "baseline.json", monkeypatch, [100, 0])
    passing = suite_file(tmp_path / "passing.json", monkeypatch, [99, 0])
    failing = suite_file(tmp_path / "failing.json", monkeypatch, [0, 100])
    assert check(baseline, passing)[0] == 0
    status, _, errors = check(baseline, failing)
    assert status == 1
    assert "repetition 2: realized loss increased from 0 to 100 cents" in errors


def test_suite_reports_missing_trials_and_incompatible_seed_schedules(tmp_path, monkeypatch):
    baseline = suite_file(tmp_path / "baseline.json", monkeypatch, [0, 0])
    partial = suite_file(tmp_path / "partial.json", monkeypatch, [0, None])
    status, _, errors = check(baseline, partial)
    assert status == 1
    assert "1/2 scored" in errors
    assert "candidate trial is unavailable" in errors
    incompatible = suite_file(tmp_path / "incompatible.json", monkeypatch, [0, 0], seed=50)
    status, _, errors = check(baseline, incompatible)
    assert status == 1 and "seed schedules differ" in errors
    status, _, errors = check(baseline, FIXTURES / "baseline.json")
    assert status == 1 and "artifact kinds differ" in errors
