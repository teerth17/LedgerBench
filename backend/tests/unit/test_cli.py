"""Offline help, version and usage errors for the installed CLI."""

import os
import subprocess
import sysconfig
from importlib.metadata import version
from pathlib import Path

import pytest
from rich.text import Text
from typer.testing import CliRunner

from ledgerbench.cli import app

runner = CliRunner()


@pytest.fixture(autouse=True)
def unusable_runtime_settings(monkeypatch):
    monkeypatch.setenv("LEDGERBENCH_SCENARIO_ROOT", "relative-path")
    monkeypatch.setenv("POSTGRES_PORT", "invalid-port")
    monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)


@pytest.mark.parametrize("arguments", [[], ["--help"], ["-h"]])
def test_help_succeeds_without_runtime_configuration(arguments):
    result = runner.invoke(app, arguments)
    help_text = Text.from_ansi(result.stdout).plain

    assert result.exit_code == 0
    assert "Usage:" in help_text
    assert "LedgerBench financial-risk benchmark CLI." in help_text
    assert "--version" in help_text
    assert not result.stderr


def test_version_matches_the_installed_package():
    result = runner.invoke(app, ["--version"])

    assert result.exit_code == 0
    assert result.stdout == f"ledgerbench {version('ledgerbench')}\n"
    assert not result.stderr


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (["unknown-command"], "No such command"),
        (["--unknown-option"], "No such option"),
        (["--version=unexpected"], "does not take a value"),
    ],
)
def test_bad_arguments_are_usage_errors(arguments, message):
    result = runner.invoke(app, arguments)

    assert result.exit_code == 2
    assert message in Text.from_ansi(result.stderr).plain
    assert "Traceback" not in Text.from_ansi(result.output).plain


def test_installed_console_entry_point_runs_offline():
    name = "ledgerbench.exe" if os.name == "nt" else "ledgerbench"
    executable = Path(sysconfig.get_path("scripts")) / name
    result = subprocess.run(
        [str(executable), "--version"], capture_output=True, text=True, check=False, timeout=15
    )

    assert result.returncode == 0
    assert result.stdout == f"ledgerbench {version('ledgerbench')}\n"
    assert not result.stderr
