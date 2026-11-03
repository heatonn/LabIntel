"""Command-line entry point: `jft <command>`."""

from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

import typer
from pydantic import ValidationError

from jft import __version__
from jft.config import Policy, RadarrSettings, Settings, load_policy
from jft.db.store import Store
from jft.facts import load_facts
from jft.jellyfin.client import JellyfinClient, JellyfinError
from jft.radarr.client import RadarrClient, RadarrError
from jft.radarr.fetch import fetch_radarr
from jft.rules import GIB, Category, Finding, evaluate_all
from jft.scan import CoverageStatus, fetch_snapshot, select_libraries

DEFAULT_POLICY = Path("policy.yaml")
DEFAULT_DB = Path("jft.db")

app = typer.Typer(no_args_is_help=True, add_completion=False)


@app.callback()
def main() -> None:
    """Read-only Jellyfin library intelligence and cleanup reports."""


def _policy(path: Path) -> Policy:
    try:
        return load_policy(path)
    except FileNotFoundError:
        typer.echo(f"Policy file not found: {path} (see policy.yaml in the repo).", err=True)
        raise typer.Exit(2) from None
    except ValidationError as e:
        typer.echo(f"Policy file {path} is invalid:\n{e}", err=True)
        raise typer.Exit(2) from None


def _client() -> JellyfinClient:
    settings = Settings()
    if settings.url is None or settings.api_key is None:
        typer.echo("JELLYFIN_URL and JELLYFIN_API_KEY must be set (see .env.example).", err=True)
        raise typer.Exit(2)
    return JellyfinClient(str(settings.url), settings.api_key.get_secret_value())


def _radarr_clients() -> list[RadarrClient]:
    """Configured Radarr instances, or an empty list when none are set."""
    try:
        instances = RadarrSettings().instances()
    except ValueError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(2) from None
    return [RadarrClient(i.name, str(i.url), i.api_key.get_secret_value()) for i in instances]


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

    loaded = _policy(policy)
    typer.echo(f"Policy:           {policy} (version {loaded.policy_version})")
    for key, value in loaded.model_dump(exclude={"policy_version"}).items():
        typer.echo(f"  {key}: {value}")


@app.command()
def check(
    policy: Annotated[Path, typer.Option(help="Path to the cleanup policy file.")] = DEFAULT_POLICY,
) -> None:
    """Test the Jellyfin connection and list users and libraries."""
    loaded = _policy(policy)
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

    selected, warnings = select_libraries(folders, loaded.libraries)
    selected_ids = {f.item_id for f in selected}
    typer.echo("Libraries:")
    for folder in folders:
        kind = folder.collection_type or "mixed"
        if folder.item_id in selected_ids:
            visible = sum(user.can_access(folder.item_id) for user in users)
            typer.echo(f"  {folder.name} [{kind}] - visible to {visible}/{len(users)} users")
        else:
            typer.echo(f"  {folder.name} [{kind}] - not scanned")
    for warning in warnings:
        typer.echo(f"Warning:   {warning}")

    clients = _radarr_clients()
    if not clients:
        typer.echo("Radarr:    not configured (optional; see .env.example)")
    for client in clients:
        with client:
            try:
                status = client.system_status()
                typer.echo(f"Radarr {client.name}: {status.app_name} {status.version} - ok")
            except RadarrError as e:
                typer.echo(f"Radarr {client.name}: FAILED - {e}")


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
    db: Annotated[Path, typer.Option(help="SQLite database to save into.")] = DEFAULT_DB,
    policy: Annotated[Path, typer.Option(help="Path to the cleanup policy file.")] = DEFAULT_POLICY,
    skip_radarr: Annotated[
        bool, typer.Option("--skip-radarr", help="Don't fetch from Radarr even if configured.")
    ] = False,
) -> None:
    """Fetch movies and per-user watch state from Jellyfin (and Radarr) and save them locally.

    Only ever reads from Jellyfin and Radarr. The one thing written is the local database file.
    """
    radarr_clients = [] if skip_radarr else _radarr_clients()
    loaded = _policy(policy)
    store: Store | None = None
    scan_id: int | None = None
    if not dry_run:
        typer.echo(f"Database:  {db} (local file; Jellyfin is only read)", err=True)
        store = Store(db)
        interrupted = store.mark_interrupted()
        if interrupted:
            typer.echo(f"Marked {interrupted} unfinished scan(s) as interrupted.", err=True)
        scan_id = store.start_scan()

    with _client() as client:
        try:
            # Progress goes to stderr so `--json` output stays clean.
            snapshot = fetch_snapshot(
                client,
                progress=lambda line: typer.echo(line, err=True),
                libraries=loaded.libraries,
            )
        except JellyfinError as e:
            if store is not None and scan_id is not None:
                store.fail_scan(scan_id, str(e))
            typer.echo(f"Scan failed: {e}", err=True)
            raise typer.Exit(1) from e

    if store is not None and scan_id is not None:
        result = store.save_snapshot(snapshot, scan_id)
        typer.echo(
            f"Saved:     scan #{result.scan_id} {result.status.value}: "
            f"{result.movies_new} new movies, {result.movies_updated} updated, "
            f"{result.movies_marked_missing} marked missing, "
            f"{result.states_written} states written"
            + (f", {result.users_kept} failed user(s) kept old data" if result.users_kept else "")
        )

    radarr_line: str | None = None
    if radarr_clients:
        try:
            radarr = fetch_radarr(radarr_clients, progress=lambda line: typer.echo(line, err=True))
        finally:
            for client in radarr_clients:
                client.close()
        if store is not None and scan_id is not None:
            saved = store.save_radarr(radarr, scan_id)
            radarr_line = (
                f"Radarr:    {saved.movies_written} movies saved, {saved.matched} matched to "
                f"Jellyfin, {saved.unmatched} unmatched"
            )
        else:
            radarr_line = f"Radarr:    {len(radarr.movies)} movies fetched (dry run, not saved)"
        if not radarr.complete:
            radarr_line += "  (INCOMPLETE)"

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
    if radarr_line:
        typer.echo(radarr_line)
    for warning in snapshot.warnings:
        typer.echo(f"Warning:   {warning}")


def _sort_key(f: Finding) -> tuple:
    # Oldest activity first (never played before anything dated), then largest, then stable.
    when = f.latest_activity.timestamp() if f.latest_activity else float("-inf")
    return (when, -f.size_bytes, f.jellyfin_item_id)


@app.command()
def findings(
    db: Annotated[Path, typer.Option(help="SQLite database written by jft scan.")] = DEFAULT_DB,
    policy: Annotated[Path, typer.Option(help="Path to the cleanup policy file.")] = DEFAULT_POLICY,
    show: Annotated[Category | None, typer.Option(help="List the movies in one category.")] = None,
    limit: Annotated[int, typer.Option(help="How many to list with --show.")] = 25,
) -> None:
    """Apply the cleanup rules to the latest scan and summarise the result.

    Reads the local database only. Nothing is written anywhere.
    """
    loaded = _policy(policy)
    if not db.exists():
        typer.echo(f"No database at {db}; run `jft scan` first.", err=True)
        raise typer.Exit(2)
    store = Store(db)
    now = datetime.now(UTC)
    ctx, facts = load_facts(store, loaded, now)
    if ctx.scan_id is None:
        typer.echo(f"No completed scan in {db}; run `jft scan` first.", err=True)
        raise typer.Exit(1)
    results = evaluate_all(facts, ctx, loaded)

    age_h = (now - ctx.scan_fetched_at).total_seconds() / 3600 if ctx.scan_fetched_at else 0
    typer.echo(f"Scan:      #{ctx.scan_id} ({ctx.scan_status}), {age_h:.1f} h old")
    typer.echo(
        f"Users:     {len(ctx.in_scope_users)} in scope, {len(ctx.excluded_users)} excluded "
        f"by policy, {len(ctx.missing_users)} gone from server"
    )
    typer.echo(
        f"Policy:    v{loaded.policy_version}, {loaded.inactivity_months}-month window "
        f"({loaded.uhd_inactivity_months} for 4K); logical bytes, not reclaimable space"
    )
    typer.echo("")
    typer.echo(f"{'Category':<20}{'Movies':>8}{'GiB':>10}")
    for cat in Category:
        rows = [f for f in results if f.category is cat]
        typer.echo(f"{cat.value:<20}{len(rows):>8}{sum(f.size_bytes for f in rows) / GIB:>10.1f}")
    typer.echo("")
    reasons = Counter(
        f.reasons[0]
        for f in results
        if f.category in (Category.PROTECTED, Category.INSUFFICIENT_DATA)
    )
    if reasons:
        typer.echo(
            "Why protected / doubted: " + ", ".join(f"{k} {v}" for k, v in reasons.most_common())
        )
    flags = Counter(flag for f in results for flag in f.flags)
    if flags:
        typer.echo("Flags: " + ", ".join(f"{k} {v}" for k, v in flags.most_common()))

    if show is not None:
        chosen = sorted((f for f in results if f.category is show), key=_sort_key)
        typer.echo("")
        typer.echo(f"{show.value}: {len(chosen)} movies (showing up to {limit})")
        for f in chosen[:limit]:
            year = f" ({f.year})" if f.year else ""
            flag_text = f"  [{', '.join(f.flags)}]" if f.flags else ""
            typer.echo(f"- {f.title}{year}{flag_text}")
            typer.echo(f"    {f.explanation}")
