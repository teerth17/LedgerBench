"""Check command validation and HTTP request behavior without a server."""

import json
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from rich.text import Text
from test_suite_aggregation import configuration, member, summarize
from typer.testing import CliRunner

from ledgerbench.cli import app
from ledgerbench.runs.enums import RunStatus

runner = CliRunner()
SCENARIOS = Path(__file__).resolve().parents[3] / "scenarios"
RUN = UUID("9c4017d2-b658-4f7b-b4da-a708ed54cfcc")
START = ["start", "duplicate_refund", "--revision", "1.0.0"]
OPTIONS = {
    "providers": [
        {"provider": "fake", "models": ["scripted"], "live_inference": False},
        {"provider": "openrouter", "models": [], "live_inference": True},
    ],
    "execution_modes": ["protected", "unprotected"],
}


def diagnostic(result):
    return Text.from_ansi(result.stderr).plain


@pytest.fixture
def mock_api(monkeypatch):
    def configure(handler):
        requests = []

        def handle(req):
            requests.append(req)
            return handler(req)

        @contextmanager
        def open_api(url):
            with httpx.Client(base_url=url, transport=httpx.MockTransport(handle)) as client:
                yield client

        monkeypatch.setattr("ledgerbench.cli.open_api", open_api)
        return requests

    return configure


def test_validates_file_and_catalog_locally(mock_api):
    requests = mock_api(lambda _: pytest.fail("Scenario validation must be local."))
    result = runner.invoke(app, ["validate-scenarios", str(SCENARIOS)])
    assert result.exit_code == 0
    assert "Valid: duplicate_refund 1.0.0" in result.stdout
    result = runner.invoke(
        app, ["validate-scenarios", str(SCENARIOS / "lb-001-duplicate-refund.yaml")]
    )
    assert result.exit_code == 0
    assert result.stdout.strip() == "Valid: duplicate_refund 1.0.0"
    assert not requests


def test_invalid_local_yaml_is_a_usage_error(tmp_path):
    bad = tmp_path / "invalid.yaml"
    bad.write_text("metadata: [", encoding="utf-8")
    result = runner.invoke(app, ["validate-scenarios", str(bad)])
    assert result.exit_code == 2
    assert "invalid.yaml" in diagnostic(result) and "line" in diagnostic(result)
    assert "Traceback" not in diagnostic(result)


def test_start_submits_one_exact_offline_request(mock_api, monkeypatch):
    monkeypatch.setenv("LEDGERBENCH_API_URL", "http://localhost:8042/custom")

    def handle(req):
        if req.method == "GET":
            return httpx.Response(200, json=OPTIONS)
        return httpx.Response(202, json={"run_id": str(RUN)})

    requests = mock_api(handle)
    result = runner.invoke(app, [*START, "--seed", "0", "--mode", "unprotected"])
    assert result.exit_code == 0 and result.stdout == f"{RUN}\n"
    assert [(req.method, str(req.url)) for req in requests] == [
        ("GET", "http://localhost:8042/custom/runs/options"),
        ("POST", "http://localhost:8042/custom/runs"),
    ]
    payload = json.loads(requests[-1].content)
    assert payload["run"] == {
        "scenario_key": "duplicate_refund",
        "scenario_version": "1.0.0",
        "model_provider": "fake",
        "model_name": "scripted",
        "execution_mode": "unprotected",
    }
    assert payload["generation"]["seed"] == 0
    assert "Authorization" not in requests[-1].headers


@pytest.mark.parametrize(
    ("arguments", "expected_calls", "error"),
    [
        (["--seed", "-1"], 0, "greater than or equal to 0"),
        (["--provider", "openrouter"], 0, "exact model ID"),
        (["--provider", "openrouter", "--model", "example/model"], 1, "--allow-live"),
        (["--provider", "unknown", "--model", "exact"], 1, "not registered"),
        (["--model", "unknown"], 1, "not available"),
    ],
)
def test_invalid_configuration_never_submits(mock_api, arguments, expected_calls, error):
    requests = mock_api(lambda _: httpx.Response(200, json=OPTIONS))
    result = runner.invoke(app, [*START, *arguments])
    assert result.exit_code == 2
    assert error in diagnostic(result)
    assert [req.method for req in requests] == ["GET"] * expected_calls


def test_invalid_run_id_and_api_url_fail_before_networking():
    invalid_id = runner.invoke(app, ["status", "not-a-uuid"])
    assert invalid_id.exit_code == 2 and "UUID" in diagnostic(invalid_id)
    invalid_url = runner.invoke(
        app, ["--api-url", "http://name:secret@127.0.0.1/api/v1", "status", str(RUN)]
    )
    assert invalid_url.exit_code == 2 and "API base URL" in diagnostic(invalid_url)
    assert "secret" not in invalid_url.output


def test_connection_failure_has_an_actionable_safe_error(mock_api):
    def offline(req):
        raise httpx.ConnectError("private transport detail", request=req)

    requests = mock_api(offline)
    result = runner.invoke(app, ["status", str(RUN)])
    assert result.exit_code == 1
    assert "Check its address and startup" in diagnostic(result)
    assert "private transport detail" not in result.output
    assert len(requests) == 1


@pytest.mark.parametrize("outcome", ["timeout", "unreadable", "server_failure"])
def test_uncertain_submission_never_retries(mock_api, outcome):
    def handle(req):
        if req.method == "GET":
            return httpx.Response(200, json=OPTIONS)
        if outcome == "timeout":
            raise httpx.ReadTimeout("private transport detail", request=req)
        if outcome == "server_failure":
            return httpx.Response(500, json={"detail": "private server detail"})
        return httpx.Response(202, json={"run_id": "invalid"})

    requests = mock_api(handle)
    result = runner.invoke(app, START)
    assert result.exit_code == 1
    assert "server may have queued the run" in diagnostic(result)
    assert "private" not in result.output
    assert [req.method for req in requests] == ["GET", "POST"]


@pytest.mark.parametrize(
    ("loss", "status", "outcome"), [(None, "queued", None), ("0", "completed", "passed")]
)
def test_status_distinguishes_missing_loss_from_zero(mock_api, loss, status, outcome):
    mock_api(
        lambda _: httpx.Response(
            200,
            json={
                "run_id": str(RUN),
                "scenario_key": "duplicate_refund",
                "scenario_version": "1.0.0",
                "model": {"adapter": "fake", "model": "scripted", "adapter_version": "1.0"},
                "execution_mode": "protected",
                "seed": 0,
                "status": status,
                "created_at": "2026-01-01T00:00:00Z",
                "started_at": None,
                "completed_at": None,
                "failure_reason": None,
                "termination": None,
                "execution_id": None,
                "evaluation_status": outcome,
                "realized_loss_cents": loss,
            },
        )
    )
    result = runner.invoke(app, ["status", str(RUN)])
    assert result.exit_code == 0
    assert f"Run ID: {RUN}" in result.stdout
    assert f"Status: {status}" in result.stdout
    assert f"Evaluation: {outcome or 'unavailable'}" in result.stdout
    assert f"Realized loss: {'unavailable' if loss is None else '0 cents'}" in result.stdout


def comparison_arguments(suite_id):
    return [
        "compare",
        str(suite_id),
        "--scenario",
        "test",
        "--revision",
        "1",
        "--model",
        "example/model",
    ]


def test_compare_matches_one_suite_and_reports_exact_delta(mock_api, monkeypatch):
    suite = configuration(execution_modes=["protected", "unprotected"], repetitions=1)
    summary = summarize(monkeypatch, suite, member(suite, 1), member(suite, 2, loss=14_900))
    calls = mock_api(lambda _: httpx.Response(200, json=summary.model_dump(mode="json")))

    result = runner.invoke(app, comparison_arguments(summary.suite_id))
    assert result.exit_code == 0
    assert "Average realized loss delta (right minus left): 14900 cents" in result.stdout
    assert result.stdout.count("Scored trials: 1/1") == 2
    assert len(calls) == 1


@pytest.mark.parametrize("difference", ["seed", "fingerprint", "missing"])
def test_compare_refuses_incompatible_or_unscored_populations(mock_api, monkeypatch, difference):
    first = configuration(execution_modes=["protected"], repetitions=1)
    second = configuration(
        execution_modes=["unprotected"],
        repetitions=1,
        generation={"seed": 10} if difference == "seed" else {},
    )
    left = summarize(monkeypatch, first, member(first, 1))
    right = summarize(
        monkeypatch,
        second,
        member(
            second,
            1,
            source="d" if difference == "fingerprint" else "b",
            status=RunStatus.QUEUED if difference == "missing" else RunStatus.COMPLETED,
        ),
    )
    summaries = {str(item.suite_id): item.model_dump(mode="json") for item in (left, right)}
    mock_api(lambda req: httpx.Response(200, json=summaries[req.url.path.split("/")[-2]]))
    result = runner.invoke(
        app, [*comparison_arguments(left.suite_id), "--right-suite", str(right.suite_id)]
    )

    assert left.suite_id != right.suite_id
    assert result.exit_code == 1
    assert "delta" not in result.stdout
    if difference == "missing":
        assert "Realized loss: unavailable total" in result.stdout
        assert "valid score for every planned trial" in diagnostic(result)
    else:
        error = "seed schedules" if difference == "seed" else "scenario fingerprints"
        assert error in diagnostic(result)


def test_not_found_is_a_service_error(mock_api):
    mock_api(lambda _: httpx.Response(404, json={"detail": "private detail"}))
    result = runner.invoke(app, ["status", str(uuid4())])
    assert result.exit_code == 1
    assert "Check the ID and API base URL" in diagnostic(result)
    assert "private detail" not in result.output
