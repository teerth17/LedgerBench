"""The installed LedgerBench command group."""

from typing import Annotated

import typer

from ledgerbench.core.config import get_package_version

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
) -> None:
    if show_version:
        typer.echo(f"ledgerbench {get_package_version()}")
        raise typer.Exit()
    if context.invoked_subcommand is None:
        help_text = context.get_help()
        if help_text:
            typer.echo(help_text)
