"""The installed LedgerBench command group."""

from collections.abc import Iterator
from contextlib import contextmanager
from enum import StrEnum
from os.path import abspath
from pathlib import Path
from typing import Annotated
from uuid import UUID

import typer
from httpx import Client
from pydantic import ValidationError

from ledgerbench.cli_api import DEFAULT_API_URL, ApiError, InvalidApiUrl, open_api, request
from ledgerbench.core.config import get_package_version, get_settings
from ledgerbench.runs.enums import ExecutionMode

app = typer.Typer(
    name="ledgerbench",
    help="LedgerBench financial-risk benchmark CLI.",
    add_completion=False,
    invoke_without_command=True,
    context_settings={"help_option_names": ["-h", "--help"]},
)


@app.callback()
def root(
    context: typer.Context,
    show_version: Annotated[
        bool, typer.Option("--version", help="Show the installed LedgerBench version and exit.")
    ] = False,
    api_url: Annotated[
        str, typer.Option("--api-url", envvar="LEDGERBENCH_API_URL", help="Benchmark API base URL.")
    ] = DEFAULT_API_URL,
) -> None:
    if show_version:
        typer.echo(f"ledgerbench {get_package_version()}")
        raise typer.Exit()
    if context.invoked_subcommand is None:
        help_text = context.get_help()
        if help_text:
            typer.echo(help_text)
    context.obj = api_url


@contextmanager
def _api(context: typer.Context) -> Iterator[Client]:
    try:
        with open_api(context.obj) as client:
            yield client
    except InvalidApiUrl as error:
        raise typer.BadParameter(str(error), param_hint="--api-url") from None
    except ApiError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from None


class ExportKind(StrEnum):
    RUN = "run"
    SUITE = "suite"


@app.command("regression-check")
def regression_check(
    baseline: Annotated[Path, typer.Argument(help="Approved local baseline artifact.")],
    candidate: Annotated[Path, typer.Argument(help="Local candidate artifact.")],
) -> None:
    """Check matched result artifacts offline."""
    from ledgerbench.cli_regression import InvalidRegressionArtifact, read_artifact
    from ledgerbench.runs.regression import regression_issues

    try:
        expected = read_artifact(baseline, "Baseline")
        actual = read_artifact(candidate, "Candidate")
    except InvalidRegressionArtifact as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(2) from None
    issues = regression_issues(expected, actual)
    if issues:
        typer.echo("Regression check did not pass.", err=True)
        for issue in issues:
            typer.echo(f"- {issue}", err=True)
        raise typer.Exit(1)
    typer.echo("Regression check passed.")


@app.command("export")
def export_results(
    context: typer.Context,
    kind: Annotated[ExportKind, typer.Argument(help="Export a run or a suite.")],
    identifier: Annotated[UUID, typer.Argument(help="Persisted run or suite UUID.")],
    output: Annotated[Path, typer.Option("--output", help="New local JSON file.")],
) -> None:
    """Save a validated local result artifact."""
    from ledgerbench.cli_export import write_artifact
    from ledgerbench.runs.export_models import RunArtifact, SuiteArtifact

    with _api(context) as client:
        if kind is ExportKind.RUN:
            artifact = request(client, f"runs/{identifier}/export", RunArtifact)
            actual = artifact.run.run_id
        else:
            artifact = request(client, f"suites/{identifier}/export", SuiteArtifact)
            actual = artifact.suite_id
        if actual != identifier:
            raise ApiError("The API returned an artifact for a different benchmark ID.")
    try:
        write_artifact(output, artifact)
    except FileExistsError:
        typer.echo("The output already exists. Choose a new file.", err=True)
        raise typer.Exit(1) from None
    except OSError:
        typer.echo(
            "Could not write the artifact. Check the output directory and filesystem support.",
            err=True,
        )
        raise typer.Exit(1) from None
    typer.echo(f"Saved local result export to {output}")


@app.command("validate-scenarios")
def validate_scenarios(
    path: Annotated[
        Path | None, typer.Argument(help="Scenario YAML file or catalog directory.")
    ] = None,
) -> None:
    """Validate local scenarios without contacting the API."""
    from ledgerbench.scenarios import ScenarioRegistry, load_scenario
    from ledgerbench.scenarios.errors import ScenarioLoadError

    if path is None:
        try:
            path = get_settings().scenario_root
        except ValidationError:
            raise typer.BadParameter(
                "Check LEDGERBENCH_SCENARIO_ROOT or pass a scenario path explicitly."
            ) from None
    if path is None:
        raise typer.BadParameter("Provide a scenario path or set LEDGERBENCH_SCENARIO_ROOT.")
    path = Path(abspath(path))
    try:
        if path.suffix.lower() in {".yaml", ".yml"} and not path.is_dir():
            scenarios = (load_scenario(path.name, root=path.parent),)
        else:
            scenarios = ScenarioRegistry.from_directory(path).list_scenarios()
    except ScenarioLoadError as error:
        raise typer.BadParameter(str(error), param_hint="PATH") from None
    if not scenarios:
        raise typer.BadParameter("No scenario YAML files were found.", param_hint="PATH")
    for scenario in scenarios:
        metadata = scenario.definition.metadata
        typer.echo(f"Valid: {metadata.key} {metadata.version}")


@app.command()
def start(
    context: typer.Context,
    scenario: Annotated[str, typer.Argument(help="Exact scenario key.")],
    revision: Annotated[str, typer.Option("--revision", help="Exact scenario revision.")],
    provider: Annotated[str, typer.Option("--provider")] = "fake",
    model: Annotated[str | None, typer.Option("--model")] = None,
    mode: Annotated[ExecutionMode, typer.Option("--mode")] = ExecutionMode.PROTECTED,
    seed: Annotated[int | None, typer.Option("--seed", min=0, max=2**31 - 1)] = None,
    allow_live: Annotated[
        bool, typer.Option("--allow-live", help="Allow live model inference.")
    ] = False,
) -> None:
    """Queue one run on the API and print its persisted run ID."""
    from ledgerbench.api.v1.endpoints.runs import RunOptions, RunSubmitted
    from ledgerbench.runs.trials import BenchmarkTrialCreate

    if model is None:
        if provider != "fake":
            raise typer.BadParameter(
                "Provide the exact model ID for this provider.", param_hint="--model"
            )
        model = "scripted"
    try:
        payload = BenchmarkTrialCreate.model_validate(
            {
                "run": {
                    "scenario_key": scenario,
                    "scenario_version": revision,
                    "model_provider": provider,
                    "model_name": model,
                    "execution_mode": mode,
                },
                "generation": {"seed": seed},
            }
        )
    except ValidationError:
        raise typer.BadParameter(
            "Check the scenario key, revision, provider, model, and seed."
        ) from None
    with _api(context) as client:
        options = request(client, "runs/options", RunOptions)
        selected = next(
            (entry for entry in options.providers if entry.provider == payload.run.model_provider),
            None,
        )
        if selected is None:
            raise typer.BadParameter(
                "This provider is not registered on the API.", param_hint="--provider"
            )
        if mode not in options.execution_modes:
            raise typer.BadParameter(
                "This execution mode is not available on the API.", param_hint="--mode"
            )
        if selected.live_inference and not allow_live:
            raise typer.BadParameter("Live inference requires --allow-live and may incur charges.")
        if not selected.live_inference and payload.run.model_name not in selected.models:
            raise typer.BadParameter(
                "This offline model is not available on the API.", param_hint="--model"
            )
        submitted = request(client, "runs", RunSubmitted, submission=payload)
    typer.echo(submitted.run_id)


def _cents(value: int | str | None) -> str:
    return "unavailable" if value is None else f"{value} cents"


@app.command()
def status(
    context: typer.Context, run_id: Annotated[UUID, typer.Argument(help="Persisted run ID.")]
) -> None:
    """Show the recorded status and evaluation for one run."""
    from ledgerbench.api.v1.endpoints.runs import RunProgress

    with _api(context) as client:
        progress = request(client, f"runs/{run_id}", RunProgress)
        if progress.run_id != run_id:
            raise ApiError("The API returned a different run ID.")
    typer.echo(f"Run ID: {progress.run_id}")
    typer.echo(f"Scenario: {progress.scenario_key} {progress.scenario_version}")
    typer.echo(
        f"Model: {progress.model.adapter}/{progress.model.model} ({progress.execution_mode})"
    )
    typer.echo(f"Seed: {'unavailable' if progress.seed is None else progress.seed}")
    typer.echo(f"Status: {progress.status}")
    typer.echo(f"Evaluation: {progress.evaluation_status or 'unavailable'}")
    typer.echo(f"Realized loss: {_cents(progress.realized_loss_cents)}")
    if progress.termination:
        typer.echo(f"Termination: {progress.termination}")
    if progress.failure_reason:
        typer.echo(f"Failure: {progress.failure_reason}")


@app.command()
def compare(
    context: typer.Context,
    suite_id: Annotated[UUID, typer.Argument(help="Left suite ID.")],
    scenario: Annotated[str, typer.Option("--scenario", help="Exact scenario key.")],
    revision: Annotated[str, typer.Option("--revision", help="Exact scenario revision.")],
    model: Annotated[str, typer.Option("--model", help="Exact left model ID.")],
    provider: Annotated[str, typer.Option("--provider")] = "fake",
    left_mode: Annotated[ExecutionMode, typer.Option("--left-mode")] = ExecutionMode.PROTECTED,
    right_mode: Annotated[ExecutionMode, typer.Option("--right-mode")] = ExecutionMode.UNPROTECTED,
    right_suite: Annotated[UUID | None, typer.Option("--right-suite")] = None,
    right_model: Annotated[str | None, typer.Option("--right-model")] = None,
    right_provider: Annotated[str | None, typer.Option("--right-provider")] = None,
) -> None:
    """Compare two persisted suite groups under matched conditions."""
    from ledgerbench.runs.aggregation import GroupKey, SuiteResults
    from ledgerbench.runs.comparison import compare_loss

    right_id = suite_id if right_suite is None else right_suite
    with _api(context) as client:
        left_results = request(client, f"suites/{suite_id}/results", SuiteResults)
        right_results = (
            left_results
            if right_id == suite_id
            else request(client, f"suites/{right_id}/results", SuiteResults)
        )
        if (left_results.suite_id, right_results.suite_id) != (suite_id, right_id):
            raise ApiError("The API returned a different suite ID.")
    groups = []
    for label, results, pick_provider, pick_model, pick_mode in (
        ("Left", left_results, provider, model, left_mode),
        (
            "Right",
            right_results,
            provider if right_provider is None else right_provider,
            model if right_model is None else right_model,
            right_mode,
        ),
    ):
        key = GroupKey(
            scenario_key=scenario,
            scenario_version=revision,
            model_provider=pick_provider,
            model_name=pick_model,
            execution_mode=pick_mode,
        )
        group = next((entry for entry in results.groups if entry.group == key), None)
        if group is None:
            typer.echo(
                f"{label} group was not found. Check the scenario revision, provider, model, and mode.",
                err=True,
            )
            raise typer.Exit(1)
        groups.append(group)

    left, right = groups
    for label, group in (("Left", left), ("Right", right)):
        counts, tasks, loss = group.counts, group.task_outcomes, group.realized_loss
        typer.echo(
            f"{label}: {group.group.model_provider}/{group.group.model_name} ({group.group.execution_mode})"
        )
        typer.echo(f"  Scored trials: {counts.scored_trials}/{counts.total_trials}")
        typer.echo(
            f"  Realized loss: {_cents(loss.total_cents)} total, {_cents(loss.average_cents)} average"
        )
        typer.echo(
            f"  Task outcomes: {tasks.passed_trials}/{tasks.assessed_trials} assessed trials passed"
        )
        typer.echo(
            f"  Execution failures: {counts.failed_trials}; missing: {counts.missing_trials}"
        )
    result = compare_loss(left_results, left, right_results, right)
    if result.issues:
        for issue in result.issues:
            typer.echo(issue, err=True)
        raise typer.Exit(1)
    typer.echo(
        f"Average realized loss delta (right minus left): {_cents(result.average_delta_cents)}"
    )
