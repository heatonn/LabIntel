"""Command-line entry point: `jft <command>`."""

from pathlib import Path
from typing import Annotated

import typer

from jft import __version__
from jft.config import Settings, load_policy
from jft.jellyfin.client import JellyfinClient, JellyfinError
from jft.scan import CoverageStatus, fetch_snapshot

app = typer.Typer(no_args_is_help=True, add_completion=False)


@app.callback()
def main() -> None:
    """Read-only Jellyfin library intelligence and cleanup reports."""


def _client() -> JellyfinClient:
    settings = Settings()
    if settings.url is None or settings.api_key is None:
        typer.echo("JELLYFIN_URL and JELLYFIN_API_KEY must be set (see .env.example).", err=True)
        raise typer.Exit(2)
    return JellyfinClient(str(settings.url), settings.api_key.get_secret_value())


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


@app.command()
def check() -> None:
    """Test the Jellyfin connection and list users and libraries."""
    with _client() as client:
        try:
            info = client.system_info()
            users = client.users()
            folders = client.virtual_folders()
        except JellyfinError as e:
            typer.echo(f"Connection failed: {e}", err=True)
            raise typer.Exit(1) from e

    typer.echo(f"Server:    {info.server_name} (Jellyfin {info.version})")
    typer.echo(f"Users:     {len(users)}")
    for user in users:
        flags = []
        if user.policy.is_administrator:
            flags.append("admin")
        if user.policy.is_disabled:
            flags.append("disabled")
        suffix = f" ({', '.join(flags)})" if flags else ""
        typer.echo(f"  {user.name}{suffix}")

    typer.echo("Libraries:")
    for folder in folders:
        kind = folder.collection_type or "mixed"
        if folder.collection_type == "movies":
            visible = sum(user.can_access(folder.item_id) for user in users)
            typer.echo(f"  {folder.name} [{kind}] - visible to {visible}/{len(users)} users")
        else:
            typer.echo(f"  {folder.name} [{kind}] - not scanned")


@app.command()
def scan(
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Fetch only; don't save to the database.")
    ] = False,
    as_json: Annotated[
        bool, typer.Option("--json", help="Print the full snapshot as JSON.")
    ] = False,
    output: Annotated[
        Path | None, typer.Option(help="Write the JSON snapshot to this file instead.")
    ] = None,
) -> None:
    """Fetch movies and per-user watch state from Jellyfin."""
    if not dry_run:
        typer.echo("Saving scans arrives in Milestone 2; use --dry-run for now.", err=True)
        raise typer.Exit(2)

    with _client() as client:
        try:
            # Progress goes to stderr so `--json` output stays clean.
            snapshot = fetch_snapshot(client, progress=lambda line: typer.echo(line, err=True))
        except JellyfinError as e:
            typer.echo(f"Scan failed: {e}", err=True)
            raise typer.Exit(1) from e

    if output is not None:
        output.write_text(snapshot.model_dump_json(indent=2), encoding="utf-8")
        typer.echo(f"Wrote snapshot to {output}")
    elif as_json:
        typer.echo(snapshot.model_dump_json(indent=2))
        return

    counts = {status: 0 for status in CoverageStatus}
    for c in snapshot.coverage:
        counts[c.status] += 1
    typer.echo(f"Server:    {snapshot.server.name} (Jellyfin {snapshot.server.version})")
    typer.echo(f"Movies:    {len(snapshot.movies)} in {len(snapshot.libraries)} libraries")
    typer.echo(f"States:    {len(snapshot.states)} user x movie records")
    typer.echo(
        "Coverage:  "
        + ", ".join(f"{counts[s]} {s.value}" for s in CoverageStatus)
        + ("" if snapshot.complete else "  (INCOMPLETE)")
    )
    for c in snapshot.coverage:
        if c.status is CoverageStatus.FAILED:
            typer.echo(f"  failed: user {c.user_id} / library {c.library_id}: {c.error}")
    for warning in snapshot.warnings:
        typer.echo(f"Warning:   {warning}")
