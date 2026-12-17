"""Application configuration and loopback HTTP smoke tests."""

import json
import os
import socket
import unittest
from collections.abc import Iterator
from contextlib import closing, contextmanager
from http.client import HTTPConnection
from importlib.metadata import version
from threading import Thread
from time import monotonic, sleep
from unittest.mock import patch

import uvicorn
from fastapi import FastAPI
from pydantic import SecretStr, ValidationError

from ledgerbench.core.config import DatabaseSettings, Settings
from ledgerbench.main import create_app

TEST_DATABASE = DatabaseSettings(_env_file=None, password=SecretStr("synthetic"))


@contextmanager
def running_server(app: FastAPI) -> Iterator[int]:
    """Start Uvicorn on a free loopback port and shut it down after the test."""
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = monotonic() + 5
            while not server.started:
                if not thread.is_alive() or monotonic() >= deadline:
                    raise RuntimeError("Uvicorn did not start on loopback")
                sleep(0.01)
            yield port
        finally:
            server.should_exit = True
            thread.join(timeout=5)
            if thread.is_alive():
                raise RuntimeError("Uvicorn did not shut down")


def request(port: int, method: str, path: str) -> tuple[int, bytes]:
    """Send a real HTTP request to the temporary server."""
    with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as connection:
        connection.request(method, path)
        response = connection.getresponse()
        return response.status, response.read()


class ApplicationTests(unittest.TestCase):
    def test_default_http_contract(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            app = create_app(Settings(), database_settings=TEST_DATABASE)

        with running_server(app) as port:
            status, body = request(port, "GET", "/api/v1/health")
            self.assertEqual(status, 200)
            self.assertEqual(
                json.loads(body),
                {
                    "status": "healthy",
                    "service": "ledgerbench",
                    "version": version("ledgerbench"),
                    "environment": "development",
                },
            )

            for path, marker in (("/docs", b"SwaggerUIBundle"), ("/redoc", b"<redoc")):
                with self.subTest(path=path):
                    status, body = request(port, "GET", path)
                    self.assertEqual(status, 200)
                    self.assertIn(marker, body)

            status, body = request(port, "GET", "/openapi.json")
            self.assertEqual(status, 200)
            spec = json.loads(body)
            self.assertEqual(spec["info"]["title"], "LedgerBench")
            self.assertEqual(spec["info"]["version"], version("ledgerbench"))
            operation = spec["paths"]["/api/v1/health"]["get"]
            schema = operation["responses"]["200"]["content"]["application/json"]["schema"]
            self.assertEqual(schema["$ref"], "#/components/schemas/HealthResponse")
            properties = spec["components"]["schemas"]["HealthResponse"]["properties"]
            self.assertEqual(set(properties), {"status", "service", "version", "environment"})
            self.assertEqual(properties["status"]["const"], "healthy")

            status, _ = request(port, "GET", "/api/v1/nonexistent")
            self.assertEqual(status, 404)
            status, _ = request(port, "POST", "/api/v1/health")
            self.assertEqual(status, 405)

    def test_environment_and_injected_settings(self) -> None:
        with patch.dict(os.environ, {"LEDGERBENCH_ENVIRONMENT": "testing"}, clear=True):
            settings = Settings(app_name="LedgerBench Test", service_name="test-service")

        app = create_app(settings, database_settings=TEST_DATABASE)
        self.assertIs(app.state.settings, settings)
        self.assertEqual(app.title, "LedgerBench Test")
        with running_server(app) as port:
            status, body = request(port, "GET", "/api/v1/health")
            self.assertEqual(status, 200)
            payload = json.loads(body)
            self.assertEqual(payload["environment"], "testing")
            self.assertEqual(payload["service"], "test-service")

    def test_invalid_environment_is_rejected(self) -> None:
        with patch.dict(os.environ, {"LEDGERBENCH_ENVIRONMENT": "staging"}, clear=True):
            with self.assertRaises(ValidationError) as error:
                Settings()
        self.assertEqual(error.exception.errors()[0]["loc"], ("environment",))
