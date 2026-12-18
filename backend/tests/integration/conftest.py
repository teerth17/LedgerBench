"""Shared fixtures for tests using the dedicated PostgreSQL database."""

from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.schema import CreateSchema, DropSchema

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


@pytest.fixture
def journal_schema(engine, alembic_config, monkeypatch):
    """Create a fresh, bounded-lifetime schema per test or generated example."""

    @contextmanager
    def open_schema():
        schema = f"posting_test_{uuid4().hex}"
        with engine.begin() as connection:
            connection.execute(CreateSchema(schema))
        scoped = create_engine(
            engine.url,
            connect_args={"options": f"-csearch_path={schema} -cstatement_timeout=10000"},
            hide_parameters=True,
        )
        try:
            with monkeypatch.context() as schema_environment:
                schema_environment.setenv("PGOPTIONS", f"-csearch_path={schema}")
                yield scoped
        finally:
            scoped.dispose()
            with engine.begin() as connection:
                connection.execute(DropSchema(schema, cascade=True))

    return open_schema


@pytest.fixture
def isolated_journal_engine(journal_schema):
    with journal_schema() as scoped:
        yield scoped
