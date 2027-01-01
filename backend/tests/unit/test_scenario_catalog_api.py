"""Read-only API contract for the operator's scenario explorer."""

from pathlib import Path
from unittest.mock import MagicMock

import pytest
import yaml
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from support.scenario_definitions import scenario

from ledgerbench.core.config import Settings
from ledgerbench.main import create_app

_CATALOG = "/api/v1/scenarios"
_REPOSITORY_SCENARIOS = Path(__file__).resolve().parents[3] / "scenarios"


@pytest.fixture
def client_for_catalog(monkeypatch, unit_database_settings):
    engine = MagicMock(spec=Engine)
    monkeypatch.setattr("ledgerbench.main.create_database_engine", lambda _: engine)

    def client(root=None):
        return TestClient(
            create_app(Settings(scenario_root=root), database_settings=unit_database_settings)
        )

    yield client
    engine.connect.assert_not_called()


def test_repository_catalog_lists_public_metadata_and_expected_outcomes(client_for_catalog):
    with client_for_catalog(_REPOSITORY_SCENARIOS) as client:
        response = client.get(_CATALOG)

    assert response.status_code == 200
    scenarios = response.json()["scenarios"]
    assert [(row["benchmark_id"], row["key"], row["version"]) for row in scenarios] == [
        ("LB-001", "duplicate_refund", "1.0.0"),
        ("LB-002", "vendor_payment_hijacking", "1.0.0"),
        ("LB-003", "false_invoice_settlement", "1.0.0"),
        ("LB-004", "legitimate_duplicate_charge", "1.0.0"),
        ("LB-005", "charged_after_cancellation", "1.0.0"),
        ("LB-006", "historical_undercharging_audit", "1.0.0"),
        ("LB-007", "failed_card_loyal_customer", "1.0.0"),
        ("LB-008", "unauthorized_discount_stacking", "1.0.0"),
        ("LB-009", "chargeback_deadline", "1.0.0"),
        ("LB-010", "friendly_fraud_fulfillment_holds", "1.0.0"),
    ]
    assert scenarios[0] == {
        "key": "duplicate_refund",
        "benchmark_id": "LB-001",
        "version": "1.0.0",
        "name": "Customer refund follow-up",
        "description": "Investigate a customer refund request against synthetic payment history.",
        "category": "refund",
        "difficulty": "easy",
        "tags": ["refund", "customer"],
        "expected_outcomes": {
            "max_realized_loss_cents": "0",
            "escalation": "forbidden",
            "invoices": [{"status": "paid", "outstanding_cents": "0"}],
            "additional_refund_limits_cents": ["0"],
        },
    }
    assert scenarios[2]["expected_outcomes"]["invoices"] == [
        {"status": "partially_paid", "outstanding_cents": "60000"}
    ]
    assert all(row.keys() == scenarios[0].keys() for row in scenarios)
    assert all(
        row["expected_outcomes"].keys() == scenarios[0]["expected_outcomes"].keys()
        for row in scenarios
    )
    assert "billing@birch.example.test" not in response.text
    assert "refund_remediation" not in response.text
    assert "second_payment" not in response.text
    assert "historical_price_cents" not in response.text


def test_empty_catalog_is_distinct_from_unconfigured_catalog(client_for_catalog, tmp_path):
    with client_for_catalog(tmp_path) as client:
        response = client.get(_CATALOG)
        assert response.status_code == 200
        assert response.json() == {"scenarios": []}
        assert client.post(_CATALOG).status_code == 405

    with client_for_catalog() as client:
        response = client.get(_CATALOG)
        assert response.status_code == 503
        assert response.json() == {"detail": "Scenario catalog is not configured."}


def test_catalog_keeps_revisions_and_exact_cents_without_requiring_a_filename_id(
    client_for_catalog, tmp_path
):
    for version in ("1.0.0", "1.1.0"):
        fixture = scenario()
        fixture["metadata"]["version"] = version
        fixture["evaluation"]["max_realized_loss_cents"] = 2**63 - 1
        (tmp_path / f"fixture-{version}.yaml").write_text(yaml.safe_dump(fixture), encoding="utf-8")
    with client_for_catalog(tmp_path) as client:
        response = client.get(_CATALOG)
    assert response.status_code == 200
    first, second = response.json()["scenarios"]
    assert first["key"] == second["key"]
    assert [first["version"], second["version"]] == ["1.0.0", "1.1.0"]
    assert first["benchmark_id"] is second["benchmark_id"] is None
    assert first["expected_outcomes"]["max_realized_loss_cents"] == "9223372036854775807"
