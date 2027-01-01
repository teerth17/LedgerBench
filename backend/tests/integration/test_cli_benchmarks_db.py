"""Run the installed CLI against the real background API and disposable PostgreSQL."""

import asyncio
import os
import socket
import subprocess
import sysconfig
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Event, Thread
from time import monotonic, sleep
from uuid import UUID

import httpx
import pytest
import uvicorn
from alembic import command
from comparison_fixture import seed_comparisons
from rich.text import Text
from test_background_runs_db import terminal
from test_mvp_scenario_baselines import ROOT

from ledgerbench.db.session import create_session_factory
from ledgerbench.main import create_app
from ledgerbench.model_adapters import FakeModelAdapter, ModelProviderRegistry, ModelResponse
from ledgerbench.scenarios import ScenarioRegistry

pytestmark = pytest.mark.integration


def test_installed_cli_submits_and_compares_through_existing_api(
    isolated_journal_engine, alembic_config, test_database_settings, monkeypatch
):
    command.upgrade(alembic_config, "head")
    sessions = create_session_factory(isolated_journal_engine)
    matched, incompatible, _ = seed_comparisons(sessions)
    monkeypatch.setattr(
        "ledgerbench.main.create_database_engine",
        lambda _: isolated_journal_engine,
    )
    entered_model, release_model = Event(), Event()

    class WaitingFake(FakeModelAdapter):
        async def generate(self, request):
            entered_model.set()
            assert await asyncio.to_thread(release_model.wait, 20)
            return await super().generate(request)

    @asynccontextmanager
    async def offline_adapter(model):
        yield WaitingFake(
            (
                ModelResponse(
                    response_id="cli-fixture-stop",
                    resolved_model=model,
                    finish_reason="stop",
                ),
            )
        )

    app = create_app(
        database_settings=test_database_settings,
        scenario_registry=ScenarioRegistry.from_directory(ROOT),
        provider_registry=ModelProviderRegistry(
            {"fake": offline_adapter},
            offline_models={"fake": ("scripted",)},
        ),
    )
    server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_config=None))
    executable = Path(sysconfig.get_path("scripts")) / (
        "ledgerbench.exe" if os.name == "nt" else "ledgerbench"
    )
    console_env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("POSTGRES_", "PG", "OPENROUTER_"))
    }
    console_env["LEDGERBENCH_SCENARIO_ROOT"] = "intentionally-invalid-relative-path"

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        address = f"http://127.0.0.1:{listener.getsockname()[1]}"
        console_env["LEDGERBENCH_API_URL"] = f"{address}/api/v1"

        def cli(*args):
            return subprocess.run(
                [str(executable), *args],
                env=console_env,
                text=True,
                capture_output=True,
                check=False,
                timeout=15,
            )

        worker = Thread(target=server.run, kwargs={"sockets": [listener]})
        worker.start()
        try:
            deadline = monotonic() + 10
            while not server.started and worker.is_alive() and monotonic() < deadline:
                sleep(0.025)
            assert server.started

            started = cli("start", "duplicate_refund", "--revision", "1.0.0", "--seed", "42")
            assert started.returncode == 0, started.stderr
            run_id = UUID(started.stdout.strip())
            assert entered_model.wait(7)
            active = cli("status", str(run_id))
            assert active.returncode == 0 and "Status: running" in active.stdout
            assert "Realized loss: unavailable" in active.stdout
            release_model.set()

            with httpx.Client(base_url=address, trust_env=False) as client:
                assert terminal(client, run_id)["status"] == "completed"
            finished = cli("status", str(run_id))
            assert finished.returncode == 0 and "Realized loss: 0 cents" in finished.stdout

            comparison = [
                "compare",
                str(matched),
                "--scenario",
                "duplicate_refund",
                "--revision",
                "1.0.0",
                "--model",
                "fixture-repeat-refund",
            ]
            report = cli(*comparison)
            assert report.returncode == 0, report.stderr
            assert "Average realized loss delta (right minus left): 14900 cents" in report.stdout
            rejected = cli(
                *comparison, "--right-suite", str(incompatible), "--right-mode", "protected"
            )
            assert rejected.returncode == 1
            assert "seed schedules differ" in Text.from_ansi(rejected.stderr).plain
            assert "delta" not in rejected.stdout
        finally:
            release_model.set()
            server.should_exit = True
            worker.join(20)
            assert not worker.is_alive()
