"""Read fake fixture exports through the CLI and persisted results API."""

from contextlib import contextmanager
from uuid import uuid4

import pytest
from comparison_fixture import seed_comparisons
from fastapi.testclient import TestClient
from test_background_runs_db import app_for as app_for
from test_background_runs_db import catalog as catalog
from typer.testing import CliRunner

from ledgerbench.cli import app
from ledgerbench.runs.export_models import RunArtifact, SuiteArtifact
from ledgerbench.runs.suites import BenchmarkSuiteService
from ledgerbench.runs.trials import BenchmarkTrialService

pytestmark = pytest.mark.integration


def test_export_reads_completed_and_incomplete_persisted_fixtures(app_for, monkeypatch, tmp_path):
    build, sessions = app_for
    matched, _, queued = seed_comparisons(sessions)
    with sessions.begin() as session:
        first_pending = BenchmarkSuiteService(session).get(queued).trials[0].run.id
        BenchmarkTrialService(session).fail(first_pending)

    runner = CliRunner()
    with TestClient(
        build(lambda: pytest.fail("Export must never open a model adapter.")),
        base_url="http://testserver/api/v1",
    ) as client:

        @contextmanager
        def local_api(_):
            yield client

        monkeypatch.setattr("ledgerbench.cli.open_api", local_api)

        output = tmp_path / "suite.json"
        result = runner.invoke(app, ["export", "suite", str(matched), "--output", str(output)])
        assert result.exit_code == 0, result.output
        suite = SuiteArtifact.model_validate_json(output.read_bytes())
        assert suite.audience == "local"
        assert suite.counts.scored_trials == 8
        assert suite.planned_seeds == (42, 43)
        assert all(trial.execution_kind == "offline_fake" for trial in suite.trials)
        refunds = {
            group.group.execution_mode: group.realized_loss.total_cents
            for group in suite.groups
            if group.group.model_name == "fixture-repeat-refund"
        }
        assert refunds == {"protected": "0", "unprotected": "29800"}

        run_id = suite.trials[0].run_id
        output = tmp_path / "run.json"
        result = runner.invoke(app, ["export", "run", str(run_id), "--output", str(output)])
        assert result.exit_code == 0, result.output
        run = RunArtifact.model_validate_json(output.read_bytes())
        assert run.run.evaluation is not None and run.run.evaluation.realized_loss_cents == "0"
        assert run.run.configuration == suite.trials[0].configuration
        assert run.run.initialized_content_sha256 == suite.trials[0].initialized_content_sha256

        response = client.get(f"suites/{queued}/export")
        assert response.status_code == 200, response.text
        assert response.headers["Cache-Control"] == "no-store"
        incomplete = SuiteArtifact.model_validate_json(response.content)
        assert (incomplete.counts.failed_trials, incomplete.counts.pending_trials) == (1, 3)
        assert incomplete.counts.scored_trials == 0
        assert all(group.realized_loss.total_cents is None for group in incomplete.groups)
        assert incomplete.trials[0].failure_code == "initialization_failed"
        assert all(trial.evaluation is None for trial in incomplete.trials)
        assert client.get(f"suites/{uuid4()}/export").status_code == 404
        assert client.get(f"runs/{uuid4()}/export").status_code == 404
