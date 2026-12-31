"""Verify the offline comparison fixture through both existing read APIs."""

import pytest
from comparison_fixture import seed_comparisons
from fastapi.testclient import TestClient
from test_background_runs_db import app_for as app_for
from test_background_runs_db import catalog as catalog

pytestmark = pytest.mark.integration


def test_comparison_fixtures_read_existing_results_and_trial_evidence(app_for):
    build, sessions = app_for
    matched, mismatched, queued = seed_comparisons(sessions)
    with TestClient(
        build(lambda: pytest.fail("Reading a comparison must not open a model"))
    ) as client:
        base = "/api/v1/suites"

        def get(suite, resource=""):
            response = client.get(f"{base}/{suite}{resource}")
            assert response.status_code == 200, response.text
            return response.json()

        summary = get(matched, "/results")
        evidence = get(matched)
        assert evidence["status"] == "finished"
        assert len(summary["groups"]) == 4
        assert summary["counts"]["scored_trials"] == 8
        assert [row["realized_loss"]["total_cents"] for row in summary["groups"]] == [
            0,
            29_800,
            0,
            0,
        ]
        assert all(row["realized_loss"]["denominator"] == 2 for row in summary["groups"])
        assert len({row["comparison"]["content_sha256"] for row in summary["groups"]}) == 1
        assert [row["configuration"]["generation"]["seed"] for row in evidence["trials"]] == [
            42,
            43,
            42,
            43,
            42,
            43,
            42,
            43,
        ]
        assert all(row["execution_id"] for row in evidence["trials"])
        assert get(mismatched, "/results")["configuration"]["generation"]["seed"] == 50
        pending = get(queued, "/results")
        assert pending["counts"]["pending_trials"] == 4
        assert pending["counts"]["scored_trials"] == 0
        assert all(row["realized_loss"]["average_cents"] is None for row in pending["groups"])
