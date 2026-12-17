"""Database settings and managed sessions without PostgreSQL."""

from contextlib import closing
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import Request
from pydantic import SecretStr, ValidationError
from sqlalchemy import create_engine, make_url, text

from ledgerbench.core.config import DatabaseSettings, load_database_settings
from ledgerbench.db.engine import build_database_url
from ledgerbench.db.session import create_session_factory, get_db_session


def test_database_environment_overrides_dotenv(tmp_path, monkeypatch):
    dotenv = tmp_path / ".env"
    dotenv.write_text(
        "POSTGRES_PORT=6543\nPOSTGRES_DB=configured_db\n"
        "POSTGRES_PASSWORD=synthetic-dotenv\nUNRELATED_SETTING=ignored\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("POSTGRES_PORT", "6544")
    monkeypatch.setenv("POSTGRES_PASSWORD", "synthetic-env")
    settings = DatabaseSettings(_env_file=dotenv)
    assert (settings.port, settings.db) == (6544, "configured_db")
    assert settings.password.get_secret_value() == "synthetic-env"
    assert DatabaseSettings(_env_file=dotenv, port=6545).port == 6545


def test_database_validation_and_sanitized_startup_error(monkeypatch):
    with pytest.raises(ValidationError) as error:
        DatabaseSettings(
            host="http://localhost",
            port=0,
            db=" ",
            user=" ",
            password=SecretStr(""),
        )
    assert {item["loc"][0] for item in error.value.errors()} == {
        "host",
        "port",
        "db",
        "user",
        "password",
    }

    monkeypatch.setenv("POSTGRES_PORT", "private-invalid-value")
    with pytest.raises(RuntimeError, match=r"POSTGRES_(PORT|PASSWORD)") as error:
        load_database_settings()
    assert "POSTGRES_PORT" in str(error.value)
    assert "POSTGRES_PASSWORD" in str(error.value)
    assert "private-invalid-value" not in str(error.value)


def test_structured_url_preserves_special_characters_and_masks_password():
    password = "a @%/: synthetic password"
    settings = DatabaseSettings(
        host="db.example.test",
        port=6543,
        db="configured_db",
        user="configured_user",
        password=SecretStr(password),
    )
    url = build_database_url(settings)
    assert url.drivername == "postgresql+psycopg"
    assert (url.host, url.port, url.database, url.username) == (
        "db.example.test",
        6543,
        "configured_db",
        "configured_user",
    )
    assert make_url(url.render_as_string(hide_password=False)).password == password
    assert password not in repr(settings)
    assert password not in repr(url)
    assert password not in settings.model_dump_json()


@pytest.mark.parametrize("raise_error", [False, True], ids=["success", "failure"])
def test_session_closes_and_rolls_back_without_implicit_commit(raise_error):
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as connection:
            connection.execute(text("CREATE TABLE session_check (id integer)"))

        factory = create_session_factory(engine)
        request = Request(
            {
                "type": "http",
                "app": SimpleNamespace(
                    state=SimpleNamespace(session_factory=factory),
                ),
            }
        )
        with closing(get_db_session(request)) as dependency:
            session = next(dependency)
            with patch.object(session, "close", wraps=session.close) as close:
                session.execute(text("INSERT INTO session_check VALUES (42)"))
                if raise_error:
                    with pytest.raises(RuntimeError, match="simulated failure"):
                        dependency.throw(RuntimeError("simulated failure"))
                else:
                    with pytest.raises(StopIteration):
                        next(dependency)
                close.assert_called_once()

        assert not session.in_transaction()
        with engine.connect() as connection:
            assert connection.scalar(text("SELECT count(*) FROM session_check")) == 0
    finally:
        engine.dispose()
