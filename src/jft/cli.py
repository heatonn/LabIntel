"""Command-line entry point: `jft <command>`."""

from pathlib import Path
from typing import Annotated

import typer

from jft import __version__
from jft.config import Settings, load_policy

app = typer.Typer(no_args_is_help=True, add_completion=False)


@app.callback()
def main() -> None:
    """Read-only Jellyfin library intelligence and cleanup reports."""


@app.command()
def version() -> None:
    """Print the toolkit version."""
    typer.echo(__version__)


@app.command()
def config(
    policy: Annotated[Path, typer.Option(help="Path to the cleanup policy file.")] = Path(
        "policy.yaml"
    ),
) -> None:
    """Show the current configuration with secrets redacted."""
    settings = Settings()
    typer.echo(f"Jellyfin URL:     {settings.url or 'missing'}")
    typer.echo(f"Jellyfin API key: {'configured' if settings.api_key else 'missing'}")

    loaded = load_policy(policy)
    typer.echo(f"Policy:           {policy} (version {loaded.policy_version})")
    for key, value in loaded.model_dump(exclude={"policy_version"}).items():
        typer.echo(f"  {key}: {value}")
