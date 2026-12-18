"""Shared test configuration and database isolation."""

import os
from pathlib import Path

import psycopg
import pytest
from pydantic import SecretStr, ValidationError
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError
from support.ledger_profiles import configure_profiles

from ledgerbench.core.config import DatabaseSettings, Settings, get_settings

TEST_DATABASE_NAME = "ledgerbench_test"
TEST_DATABASE_VARIABLE = "LEDGERBENCH_TEST_DATABASE_URL"

configure_profiles()


def pytest_addoption(parser):
    parser.addoption(
        "--run-extended", action="store_true", help="Include the extended ledger workload"
    )


def pytest_collection_modifyitems(config, items):
    if config.getoption("--run-extended"):
        return
    extended = [item for item in items if item.get_closest_marker("extended")]
    if extended:
        items[:] = [item for item in items if not item.get_closest_marker("extended")]
        config.hook.pytest_deselected(items=extended)


@pytest.fixture(autouse=True)
def isolate_unit_tests(request, monkeypatch):
    if request.node.get_closest_marker("integration"):
        yield
        return

    for field in Settings.model_fields:
        monkeypatch.delenv(f"LEDGERBENCH_{field.upper()}", raising=False)
    for field in DatabaseSettings.model_fields:
        monkeypatch.delenv(f"POSTGRES_{field.upper()}", raising=False)
    monkeypatch.setitem(DatabaseSettings.model_config, "env_file", None)

    def unexpected_connection(*args, **kwargs):
        pytest.fail("Unit tests must not connect to PostgreSQL")

    monkeypatch.setattr(psycopg, "connect", unexpected_connection)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def unit_database_settings():
    return DatabaseSettings(password=SecretStr("synthetic password"))


def _explicit_integration_selection(config):
    return bool(config.option.markexpr or config.option.keyword) or any(
        "integration" in Path(argument.split("::", 1)[0]).parts for argument in config.args
    )


@pytest.fixture(scope="session")
def test_database_settings(pytestconfig):
    raw_url = os.environ.get(TEST_DATABASE_VARIABLE)
    if not raw_url:
        message = f"Set {TEST_DATABASE_VARIABLE} to run the PostgreSQL integration tests."
        if _explicit_integration_selection(pytestconfig):
            pytest.fail(message, pytrace=False)
        pytest.skip(message)

    try:
        url = make_url(raw_url)
    except (ArgumentError, ValueError):
        pytest.fail(f"{TEST_DATABASE_VARIABLE} is not a valid SQLAlchemy URL.", pytrace=False)

    if url.database != TEST_DATABASE_NAME or url.username != TEST_DATABASE_NAME:
        pytest.fail(
            f"{TEST_DATABASE_VARIABLE} must use database and role {TEST_DATABASE_NAME}.",
            pytrace=False,
        )
    if (
        url.drivername != "postgresql+psycopg"
        or not url.host
        or url.port is None
        or not url.password
        or url.query
    ):
        pytest.fail(
            f"{TEST_DATABASE_VARIABLE} requires postgresql+psycopg, an explicit host, "
            "port and password, and no URL query options.",
            pytrace=False,
        )

    try:
        return DatabaseSettings(
            _env_file=None,
            host=url.host,
            port=url.port,
            db=url.database,
            user=url.username,
            password=SecretStr(url.password),
        )
    except ValidationError:
        pytest.fail(
            f"{TEST_DATABASE_VARIABLE} contains invalid connection settings.", pytrace=False
        )
