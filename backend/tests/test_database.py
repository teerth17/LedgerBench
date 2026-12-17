"""Tests for database settings and readiness without a live database."""

import json
import os
import unittest
from unittest.mock import MagicMock, patch

from pydantic import SecretStr, ValidationError
from sqlalchemy import Engine
from sqlalchemy.exc import OperationalError, TimeoutError

from ledgerbench.core.config import DatabaseSettings
from ledgerbench.db.engine import build_database_url
from ledgerbench.main import create_app
from test_application import request, running_server


class DatabaseTests(unittest.TestCase):
    def test_database_settings_validate_and_mask_password(self) -> None:
        synthetic = "a @%/: synthetic password"
        with patch.dict(os.environ, {"POSTGRES_PORT": "6543"}, clear=True):
            settings = DatabaseSettings(_env_file=None, password=SecretStr(synthetic))
            with self.assertRaises(ValidationError):
                DatabaseSettings(_env_file=None, password=SecretStr(""))
            with self.assertRaises(ValidationError) as error:
                DatabaseSettings(
                    _env_file=None,
                    host="http://localhost",
                    port=0,
                    db=" ",
                    user=" ",
                    password=SecretStr(synthetic),
                )
            self.assertEqual(
                {item["loc"][0] for item in error.exception.errors()},
                {"host", "port", "db", "user"},
            )

        url = build_database_url(settings)
        self.assertEqual(url.port, 6543)
        self.assertEqual(url.password, synthetic)
        self.assertNotIn(synthetic, repr(settings))
        self.assertNotIn(synthetic, repr(url))
        self.assertNotIn(synthetic, settings.model_dump_json())

    def test_readiness_masks_database_errors_and_disposes_engine(self) -> None:
        settings = DatabaseSettings(_env_file=None, password=SecretStr("synthetic"))
        engine = MagicMock(spec=Engine)
        connection = engine.connect.return_value.__enter__.return_value
        connection.execute.return_value.scalar_one.return_value = 1
        with patch("ledgerbench.main.create_database_engine", return_value=engine) as build:
            app = create_app(database_settings=settings)
            build.assert_not_called()
            with running_server(app) as port:
                build.assert_called_once_with(settings)
                engine.connect.assert_not_called()

                status, body = request(port, "GET", "/api/v1/ready")
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(body), {
                    "status": "ready", "checks": {"database": "available"},
                })
                self.assertEqual(str(connection.execute.call_args.args[0]), "SELECT 1")
                engine.connect.return_value.__exit__.assert_called_once()

                for failure in (
                    OperationalError(None, None, RuntimeError("private connection details")),
                    TimeoutError("private connection details"),
                ):
                    with self.subTest(failure=type(failure).__name__):
                        engine.connect.side_effect = failure
                        status, body = request(port, "GET", "/api/v1/ready")
                        self.assertEqual(status, 503)
                        self.assertEqual(json.loads(body), {
                            "status": "not_ready", "checks": {"database": "unavailable"},
                        })

                status, body = request(port, "GET", "/openapi.json")
                self.assertEqual(status, 200)
                responses = json.loads(body)["paths"]["/api/v1/ready"]["get"]["responses"]
                self.assertEqual(set(responses), {"200", "503"})
            engine.dispose.assert_called_once()
