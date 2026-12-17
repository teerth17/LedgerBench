"""Integration tests against an explicitly configured PostgreSQL test database."""

from contextlib import closing
from pathlib import Path
from secrets import token_urlsafe
from types import SimpleNamespace

import pytest
from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from fastapi import Request
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import inspect, text
from sqlalchemy.exc import OperationalError

from ledgerbench.core.config import Settings
from ledgerbench.db.engine import create_database_engine
from ledgerbench.db.session import create_session_factory, get_db_session
from ledgerbench.main import create_app

pytestmark = pytest.mark.integration


@pytest.fixture
def engine(test_database_settings):
    engine = create_database_engine(test_database_settings)
    try:
        with engine.connect() as connection:
            identity = connection.execute(text("SELECT current_database(), current_user")).one()
            assert identity == ("ledgerbench_test", "ledgerbench_test")
        yield engine
    finally:
        engine.dispose()


def test_authenticated_connectivity(engine, test_database_settings):
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT 1")) == 1
        assert connection.scalar(text("SELECT inet_client_addr()")) is not None
    invalid_settings = test_database_settings.model_copy(
        update={"password": SecretStr(token_urlsafe(24))}
    )
    bad_engine = create_database_engine(invalid_settings)
    try:
        with pytest.raises(OperationalError, match="password authentication failed"):
            bad_engine.connect().close()
    finally:
        bad_engine.dispose()


def test_session_rollback_and_pool_release(engine):
    with engine.begin() as connection:
        connection.execute(text("CREATE TEMP TABLE ledgerbench_session_check (id integer)"))

    request = Request(
        {
            "type": "http",
            "app": SimpleNamespace(
                state=SimpleNamespace(session_factory=create_session_factory(engine)),
            ),
        }
    )
    try:
        with closing(get_db_session(request)) as dependency:
            session = next(dependency)
            assert session.scalar(text("SELECT 1")) == 1
            session.execute(text("INSERT INTO pg_temp.ledgerbench_session_check VALUES (42)"))
            assert (
                session.scalar(text("SELECT count(*) FROM pg_temp.ledgerbench_session_check")) == 1
            )
            with pytest.raises(RuntimeError, match="simulated failure"):
                dependency.throw(RuntimeError("simulated failure"))
        assert not session.in_transaction()
        assert engine.pool.checkedout() == 0
        with engine.connect() as connection:
            assert (
                connection.scalar(text("SELECT count(*) FROM pg_temp.ledgerbench_session_check"))
                == 0
            )
    finally:
        with engine.begin() as connection:
            connection.execute(text("DROP TABLE pg_temp.ledgerbench_session_check"))


def test_alembic_upgrade_matches_baseline_head(engine, test_database_settings, monkeypatch):
    settings = test_database_settings
    for key, value in {
        "POSTGRES_HOST": settings.host,
        "POSTGRES_PORT": str(settings.port),
        "POSTGRES_DB": settings.db,
        "POSTGRES_USER": settings.user,
        "POSTGRES_PASSWORD": settings.password.get_secret_value(),
    }.items():
        monkeypatch.setenv(key, value)

    config = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    head = ScriptDirectory.from_config(config).get_current_head()
    assert head == "42c071f2b715"
    command.upgrade(config, "head")
    with engine.connect() as connection:
        assert MigrationContext.configure(connection).get_current_revision() == head
        assert inspect(connection).get_table_names(schema="public") == ["alembic_version"]


def test_readiness_with_real_database(engine, test_database_settings):
    app = create_app(
        Settings(environment="testing", api_v1_prefix="/api/v1"),
        database_settings=test_database_settings,
    )
    with TestClient(app) as client:
        response = client.get("/api/v1/ready")
        assert response.status_code == 200
        assert response.json() == {"status": "ready", "checks": {"database": "available"}}
