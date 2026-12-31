"""Application configuration and HTTP contracts."""

from importlib.metadata import version
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import Engine
from sqlalchemy.exc import OperationalError, TimeoutError

from ledgerbench.core.config import Settings
from ledgerbench.main import create_app


def test_default_settings_and_application_metadata(unit_database_settings):
    settings = Settings()
    assert settings.model_dump() == {
        "app_name": "LedgerBench",
        "service_name": "ledgerbench",
        "app_version": version("ledgerbench"),
        "environment": "development",
        "api_v1_prefix": "/api/v1",
        "scenario_root": None,
    }
    app = create_app(database_settings=unit_database_settings)
    assert app.title == settings.app_name
    assert app.version == settings.app_version


def test_default_http_contract(unit_database_settings):
    engine = MagicMock(spec=Engine)
    with (
        patch("ledgerbench.main.create_database_engine", return_value=engine),
        TestClient(create_app(Settings(), database_settings=unit_database_settings)) as client,
    ):
        response = client.get("/api/v1/health")
        assert response.status_code == 200
        assert response.json() == {
            "status": "healthy",
            "service": "ledgerbench",
            "version": version("ledgerbench"),
            "environment": "development",
        }
        engine.connect.assert_not_called()

        for path, marker in (("/docs", "SwaggerUIBundle"), ("/redoc", "<redoc")):
            response = client.get(path)
            assert response.status_code == 200
            assert marker in response.text

        response = client.get("/openapi.json")
        assert response.status_code == 200
        spec = response.json()
        assert spec["info"]["title"] == "LedgerBench"
        assert spec["info"]["version"] == version("ledgerbench")
        operation = spec["paths"]["/api/v1/health"]["get"]
        schema = operation["responses"]["200"]["content"]["application/json"]["schema"]
        assert schema["$ref"] == "#/components/schemas/HealthResponse"
        properties = spec["components"]["schemas"]["HealthResponse"]["properties"]
        assert set(properties) == {"status", "service", "version", "environment"}
        assert properties["status"]["const"] == "healthy"
        assert client.get("/api/v1/nonexistent").status_code == 404
        assert client.post("/api/v1/health").status_code == 405
        response = client.post(
            "/api/v1/runs",
            json={
                "run": {
                    "scenario_key": "duplicate_refund",
                    "scenario_version": "1.0.0",
                    "model_provider": "openrouter",
                    "model_name": "example/model",
                    "execution_mode": "protected",
                }
            },
        )
        assert response.status_code == 503
        engine.connect.assert_not_called()


def test_injected_settings_and_environment_override(unit_database_settings, monkeypatch):
    monkeypatch.setenv("LEDGERBENCH_ENVIRONMENT", "testing")
    settings = Settings(app_name="LedgerBench Test", service_name="test-service")
    app = create_app(settings, database_settings=unit_database_settings)
    assert app.state.settings is settings
    assert app.title == "LedgerBench Test"
    with TestClient(app) as client:
        response = client.get("/api/v1/health")
        assert response.status_code == 200
        assert response.json()["environment"] == "testing"
        assert response.json()["service"] == "test-service"


def test_invalid_environment_is_rejected(monkeypatch):
    monkeypatch.setenv("LEDGERBENCH_ENVIRONMENT", "staging")
    with pytest.raises(ValidationError) as error:
        Settings()
    assert error.value.errors()[0]["loc"] == ("environment",)


def test_scenario_root_must_be_absolute(monkeypatch):
    monkeypatch.setenv("LEDGERBENCH_SCENARIO_ROOT", "scenarios")
    with pytest.raises(ValidationError) as error:
        Settings()
    assert error.value.errors()[0]["loc"] == ("scenario_root",)


def test_readiness_probes_database_and_disposes_engine(unit_database_settings):
    engine = MagicMock(spec=Engine)
    connection = engine.connect.return_value.__enter__.return_value
    connection.execute.return_value.scalar_one.return_value = 1
    with patch("ledgerbench.main.create_database_engine", return_value=engine) as build:
        app = create_app(database_settings=unit_database_settings)
        build.assert_not_called()
        with TestClient(app) as client:
            build.assert_called_once_with(unit_database_settings)
            engine.connect.assert_not_called()

            response = client.get("/api/v1/ready")
            assert response.status_code == 200
            assert response.json() == {"status": "ready", "checks": {"database": "available"}}
            assert str(connection.execute.call_args.args[0]) == "SELECT 1"
            connection.execute.return_value.scalar_one.assert_called_once()
            engine.connect.return_value.__exit__.assert_called_once()

            responses = client.get("/openapi.json").json()["paths"]["/api/v1/ready"]["get"][
                "responses"
            ]
            assert set(responses) == {"200", "503"}
        engine.dispose.assert_called_once()


@pytest.mark.parametrize("failure_type", [OperationalError, TimeoutError])
def test_readiness_sanitizes_database_errors(unit_database_settings, failure_type):
    detail = "private postgresql://test_user:synthetic-detail@localhost/test DatabaseError"
    engine = MagicMock(spec=Engine)
    engine.connect.side_effect = (
        OperationalError(None, None, RuntimeError(detail))
        if failure_type is OperationalError
        else TimeoutError(detail)
    )
    with (
        patch("ledgerbench.main.create_database_engine", return_value=engine),
        TestClient(create_app(database_settings=unit_database_settings)) as client,
    ):
        response = client.get("/api/v1/ready")
        assert response.status_code == 503
        assert response.json() == {
            "status": "not_ready",
            "checks": {"database": "unavailable"},
        }
        assert "synthetic-detail" not in response.text
        assert "postgresql://" not in response.text
        assert "DatabaseError" not in response.text
        assert client.get("/api/v1/health").status_code == 200
