"""Shared fixtures for tests using the dedicated PostgreSQL database."""

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text

from ledgerbench.db.engine import create_database_engine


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


@pytest.fixture
def alembic_config(engine, test_database_settings, monkeypatch):
    settings = test_database_settings
    for key, value in {
        "POSTGRES_HOST": settings.host,
        "POSTGRES_PORT": str(settings.port),
        "POSTGRES_DB": settings.db,
        "POSTGRES_USER": settings.user,
        "POSTGRES_PASSWORD": settings.password.get_secret_value(),
    }.items():
        monkeypatch.setenv(key, value)
    return Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))


@pytest.fixture
def migrated_engine(engine, alembic_config):
    command.upgrade(alembic_config, "head")
    return engine
