"""Command-line entry point: `jft <command>`."""

from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer
from pydantic import ValidationError

from jft import __version__, season_report
from jft.config import Policy, RadarrSettings, Settings, SonarrSettings, load_policy
from jft.db.schema import ExclusionKind
from jft.db.store import Store
from jft.facts import load_facts
from jft.jellyfin import collection as jf_collection
from jft.jellyfin.client import JellyfinClient, JellyfinError
from jft.radarr.client import RadarrClient, RadarrError
from jft.radarr.fetch import fetch_radarr
from jft.radarr.tags import apply_plan, describe, plan_tags, plan_unmark
from jft.report import SortKey, listing_lines, sort_findings, summary_lines, to_csv, to_json
from jft.rules import Category, evaluate_all
from jft.scan import CoverageStatus, fetch_snapshot, select_libraries, show_libraries
from jft.season_facts import load_season_facts
from jft.season_rules import evaluate_seasons
from jft.shows import fetch_shows
from jft.sonarr import marks
from jft.sonarr.client import SonarrClient, SonarrError
from jft.sonarr.fetch import fetch_sonarr
from jft.watchlist import fetch_watchlists


class ReportFormat(StrEnum):
    TEXT = "text"
    CSV = "csv"
    JSON = "json"


class ReportKind(StrEnum):
    MOVIES = "movies"
    SEASONS = "seasons"


DEFAULT_POLICY = Path("policy.yaml")
DEFAULT_DB = Path("jft.db")

app = typer.Typer(no_args_is_help=True, add_completion=False)


@app.callback()
def main() -> None:
    """Read-only Jellyfin library intelligence and cleanup reports."""


def _sonarr_client(writable_tags: set[str] | None = None) -> SonarrClient | None:
    """The configured Sonarr instance, or None when none is set.

    GET-only unless `writable_tags` is given; then it may create those tags and change
    season monitoring and series tags, nothing else (see jft.sonarr.client).
    """
    try:
        settings = SonarrSettings()
        if not settings.configured():
            return None
    except ValueError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(2) from None
    return SonarrClient(
        str(settings.url), settings.api_key.get_secret_value(), writable_tags=writable_tags
    )


def _policy(path: Path) -> Policy:
    try:
        return load_policy(path)
    except FileNotFoundError:
        typer.echo(f"Policy file not found: {path} (see policy.yaml in the repo).", err=True)
        raise typer.Exit(2) from None
    except ValidationError as e:
        typer.echo(f"Policy file {path} is invalid:\n{e}", err=True)
        raise typer.Exit(2) from None


def _client(writable_collection: str | None = None) -> JellyfinClient:
    """GET-only unless `writable_collection` names the one collection it may change."""
    settings = Settings()
    if settings.url is None or settings.api_key is None:
        typer.echo("JELLYFIN_URL and JELLYFIN_API_KEY must be set (see .env.example).", err=True)
        raise typer.Exit(2)
    return JellyfinClient(
        str(settings.url),
        settings.api_key.get_secret_value(),
        writable_collection=writable_collection,
    )


def _radarr_clients(writable_tags: set[str] | None = None) -> list[RadarrClient]:
    """Configured Radarr instances, or an empty list when none are set.

    Without `writable_tags` the clients are GET-only. With it they may create and apply
    exactly those tags and nothing else (see jft.radarr.client).
    """
    try:
        instances = RadarrSettings().instances()
    except ValueError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(2) from None
    return [
        RadarrClient(i.name, str(i.url), i.api_key.get_secret_value(), writable_tags=writable_tags)
        for i in instances
    ]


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

    sonarr = _sonarr_client()
    if sonarr is None:
        typer.echo("Sonarr:    not configured (optional; see .env.example)")
    else:
        with sonarr:
            try:
                status = sonarr.system_status()
                typer.echo(f"Sonarr:    {status.app_name} {status.version} - ok")
            except SonarrError as e:
                typer.echo(f"Sonarr:    FAILED - {e}")


def _watchlist_lines(loaded: Policy, snapshot, watch) -> list[str]:
    """What the scan says about the watchlists the policy protects (decision 0019)."""
    if not loaded.protect_watchlist_users:
        return []
    by_key = {u.name.lower(): u for u in snapshot.users}
    by_key.update({u.jellyfin_id.lower(): u for u in snapshot.users})
    counts: dict[str, int] = {}
    for rec in watch.items:
        counts[rec.user_id] = counts.get(rec.user_id, 0) + 1
    parts, unknown, failed = [], [], []
    for name in loaded.protect_watchlist_users:
        user = by_key.get(name.strip().lower())
        if user is None:
            unknown.append(name)
        elif user.jellyfin_id in watch.failed_users:
            failed.append(user.name)
        else:
            parts.append(f"{user.name} {counts.get(user.jellyfin_id, 0)}")
    lines = ["Watchlist: protecting " + (", ".join(parts) if parts else "nothing") + " item(s)"]
    if failed:
        lines.append(
            f"  could not read the watchlist of {', '.join(failed)}; the previous one still applies"
        )
    if unknown:
        lines.append(
            f"  protect_watchlist_users names no Jellyfin user: {', '.join(unknown)} "
            "(check the spelling)"
        )
    return lines


def _history_lines(loaded: Policy, snapshot) -> list[str]:
    """Whose watch history the policy keeps, and any name that matches no user (0020)."""
    known = {u.name.lower() for u in snapshot.users} | {
        u.jellyfin_id.lower() for u in snapshot.users
    }
    lines = []
    for key, what in (
        ("protect_watched_users", "completely watched"),
        ("protect_partially_watched_users", "partly watched"),
    ):
        names = getattr(loaded, key)
        if not names:
            continue
        good = [n for n in names if n.strip().lower() in known]
        bad = [n for n in names if n.strip().lower() not in known]
        if good:
            lines.append(f"History:   keeping everything {what} by {', '.join(good)}")
        if bad:
            lines.append(f"  {key} names no Jellyfin user: {', '.join(bad)} (check the spelling)")
    return lines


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
    skip_sonarr: Annotated[
        bool, typer.Option("--skip-sonarr", help="Don't fetch from Sonarr even if configured.")
    ] = False,
) -> None:
    """Fetch movies and per-user watch state from Jellyfin (and Radarr, Sonarr) and save them.

    Only ever reads from the servers. The one thing written is the local database file.
    """
    radarr_clients = [] if skip_radarr else _radarr_clients()
    sonarr_client = None if skip_sonarr else _sonarr_client()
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

    shows = None
    with _client() as client:
        try:
            # Progress goes to stderr so `--json` output stays clean.
            snapshot = fetch_snapshot(
                client,
                progress=lambda line: typer.echo(line, err=True),
                libraries=loaded.libraries,
            )
            if loaded.libraries != "all" and show_libraries(
                select_libraries(client.virtual_folders(), loaded.libraries)[0]
            ):
                shows = fetch_shows(
                    client,
                    progress=lambda line: typer.echo(line, err=True),
                    libraries=loaded.libraries,
                )
            watch = fetch_watchlists(
                client, snapshot.users, progress=lambda line: typer.echo(line, err=True)
            )
        except JellyfinError as e:
            if store is not None and scan_id is not None:
                store.fail_scan(scan_id, str(e))
            typer.echo(f"Scan failed: {e}", err=True)
            raise typer.Exit(1) from e

    shows_line: str | None = None
    if store is not None and scan_id is not None:
        result = store.save_snapshot(snapshot, scan_id)
        typer.echo(
            f"Saved:     scan #{result.scan_id} {result.status.value}: "
            f"{result.movies_new} new movies, {result.movies_updated} updated, "
            f"{result.movies_marked_missing} marked missing, "
            f"{result.states_written} states written"
            + (f", {result.users_kept} failed user(s) kept old data" if result.users_kept else "")
        )
        if shows is not None:
            saved_shows = store.save_shows(shows, scan_id)
            shows_line = (
                f"Shows:     {saved_shows.series_new} new series, {saved_shows.series_updated} "
                f"updated, {saved_shows.episodes_new} new episodes, "
                f"{saved_shows.episode_states_written} episode states written"
                + (
                    f", {saved_shows.series_marked_missing} series marked missing"
                    if saved_shows.series_marked_missing
                    else ""
                )
            )
        store.save_watchlists(watch, scan_id)
    elif shows is not None:
        shows_line = (
            f"Shows:     {len(shows.series)} series, {len(shows.episodes)} episodes, "
            f"{len(shows.episode_states)} episode states fetched (dry run, not saved)"
        )
    if shows is not None and not shows.complete:
        shows_line = (shows_line or "Shows:") + "  (INCOMPLETE)"

    radarr_line: str | None = None
    if radarr_clients:
        try:
            radarr = fetch_radarr(radarr_clients, progress=lambda line: typer.echo(line, err=True))
        finally:
            for rc in radarr_clients:
                rc.close()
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

    sonarr_line: str | None = None
    if sonarr_client is not None:
        with sonarr_client:
            shows = fetch_sonarr(sonarr_client, progress=lambda line: typer.echo(line, err=True))
        if store is not None and scan_id is not None:
            saved = store.save_sonarr(shows, scan_id)
            sonarr_line = (
                f"Sonarr:    {saved.series_new} new series, {saved.series_updated} updated, "
                f"{saved.seasons_written} seasons written, {saved.matched} matched to Jellyfin"
                + (
                    f", {saved.series_marked_missing} marked missing"
                    if saved.series_marked_missing
                    else ""
                )
            )
        else:
            sonarr_line = (
                f"Sonarr:    {len(shows.series)} series, {len(shows.seasons)} seasons fetched "
                "(dry run, not saved)"
            )
        if not shows.complete:
            sonarr_line += "  (INCOMPLETE)"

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
    if shows_line:
        typer.echo(shows_line)
    for line in _watchlist_lines(loaded, snapshot, watch) + _history_lines(loaded, snapshot):
        typer.echo(line)
    if radarr_line:
        typer.echo(radarr_line)
    if sonarr_line:
        typer.echo(sonarr_line)
    for warning in snapshot.warnings:
        typer.echo(f"Warning:   {warning}")


def _open_store(db: Path) -> Store:
    if not db.exists():
        typer.echo(f"No database at {db}; run `jft scan` first.", err=True)
        raise typer.Exit(2)
    return Store(db)


def _evaluate(db: Path, policy: Path, store: Store | None = None):
    loaded = _policy(policy)
    return _evaluate_with(db, loaded, store or _open_store(db))


def _evaluate_with(db: Path, loaded: Policy, store: Store):
    """The movie findings under a policy object (the collection judges with a shortened one)."""
    now = datetime.now(UTC)
    ctx, facts = load_facts(store, loaded, now)
    if ctx.scan_id is None:
        typer.echo(f"No completed scan in {db}; run `jft scan` first.", err=True)
        raise typer.Exit(1)
    return loaded, ctx, evaluate_all(facts, ctx, loaded)


def _evaluate_seasons(db: Path, policy: Path, store: Store | None = None):
    loaded = _policy(policy)
    store = store or _open_store(db)
    now = datetime.now(UTC)
    ctx, facts = load_season_facts(store, loaded, now)
    if ctx.scan_id is None:
        typer.echo(f"No completed shows scan in {db}; name a TV library in the policy.", err=True)
        raise typer.Exit(1)
    return loaded, ctx, evaluate_seasons(facts, ctx, loaded)


@app.command()
def report(
    db: Annotated[Path, typer.Option(help="SQLite database written by jft scan.")] = DEFAULT_DB,
    policy: Annotated[Path, typer.Option(help="Path to the cleanup policy file.")] = DEFAULT_POLICY,
    fmt: Annotated[
        ReportFormat, typer.Option("--format", help="text summary, or csv / json export.")
    ] = ReportFormat.TEXT,
    out: Annotated[Path | None, typer.Option(help="Write the export to this file.")] = None,
    show: Annotated[
        Category | None, typer.Option(help="Only this category (lists it in text mode).")
    ] = None,
    sort: Annotated[SortKey, typer.Option(help="activity (oldest first) or size.")] = "activity",
    limit: Annotated[int, typer.Option(help="How many to list with --show in text mode.")] = 25,
    include_users: Annotated[
        bool, typer.Option("--include-users", help="Put usernames in the output.")
    ] = False,
    kind: Annotated[
        ReportKind, typer.Option("--kind", help="movies (default) or seasons (V0.2).")
    ] = ReportKind.MOVIES,
) -> None:
    """Apply the cleanup rules to the latest scan and print or export the findings.

    Reads the local database only. Sizes are logical bytes selected for review.
    """
    if kind is ReportKind.SEASONS:
        _season_report(db, policy, fmt, out, show, sort, limit, include_users)
        return
    loaded, ctx, findings = _evaluate(db, policy)
    chosen = sort_findings([f for f in findings if show is None or f.category is show], sort)

    if fmt is ReportFormat.TEXT:
        for line in summary_lines(ctx, loaded, findings):
            typer.echo(line)
        if show is not None:
            typer.echo("")
            typer.echo(f"{show.value}: {len(chosen)} movies (showing up to {limit})")
            for line in listing_lines(chosen, include_users, limit):
                typer.echo(line)
        return

    text = (
        to_csv(chosen, include_users)
        if fmt is ReportFormat.CSV
        else to_json(ctx, loaded, chosen, include_users)
    )
    if out is None:
        typer.echo(text, nl=False)
    else:
        out.write_text(text, encoding="utf-8")
        typer.echo(f"Wrote {len(chosen)} findings to {out}", err=True)


def _season_report(
    db: Path,
    policy: Path,
    fmt: ReportFormat,
    out: Path | None,
    show: Category | None,
    sort: SortKey,
    limit: int,
    include_users: bool,
) -> None:
    loaded, ctx, findings = _evaluate_seasons(db, policy)
    chosen = season_report.sort_season_findings(
        [f for f in findings if show is None or f.category is show], sort
    )
    if fmt is ReportFormat.TEXT:
        for line in season_report.summary_lines(ctx, loaded, findings):
            typer.echo(line)
        if show is not None:
            typer.echo("")
            typer.echo(f"{show.value}: {len(chosen)} seasons (showing up to {limit})")
            for line in season_report.listing_lines(chosen, include_users, limit):
                typer.echo(line)
        return
    text = (
        season_report.to_csv(chosen, include_users)
        if fmt is ReportFormat.CSV
        else season_report.to_json(ctx, loaded, chosen, include_users)
    )
    if out is None:
        typer.echo(text, nl=False)
    else:
        out.write_text(text, encoding="utf-8")
        typer.echo(f"Wrote {len(chosen)} season findings to {out}", err=True)


@app.command(hidden=True)
def findings(
    db: Annotated[Path, typer.Option()] = DEFAULT_DB,
    policy: Annotated[Path, typer.Option()] = DEFAULT_POLICY,
    show: Annotated[Category | None, typer.Option()] = None,
    limit: Annotated[int, typer.Option()] = 25,
) -> None:
    """Alias kept from Milestone 3; use `jft report`."""
    report(db=db, policy=policy, show=show, limit=limit)


def _resolve(store: Store, movie: str):
    try:
        return store.find_movie(movie)
    except LookupError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(2) from None


def _resolve_series(store: Store, query: str):
    try:
        return store.find_series(query)
    except LookupError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(2) from None


def _season_exclusion(
    store: Store, query: str, season: int, kind: ExclusionKind, reason, expires=None
) -> str:
    found = _resolve_series(store, query)
    try:
        store.add_season_exclusion(found.jellyfin_id, season, kind, reason, expires)
    except ValueError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(2) from None
    return f"{found.title} ({found.year}) season {season}"


SEASON_HELP = "Treat the name as a series and act on this season number (V0.2)."


@app.command()
def keep(
    movie: Annotated[str, typer.Argument(help="Jellyfin item ID or exact title.")],
    reason: Annotated[str | None, typer.Option(help="Why it is kept.")] = None,
    season: Annotated[int | None, typer.Option(help=SEASON_HELP)] = None,
    db: Annotated[Path, typer.Option(help="SQLite database written by jft scan.")] = DEFAULT_DB,
) -> None:
    """Protect a movie (or a season) permanently. Toolkit state only; servers untouched."""
    store = _open_store(db)
    if season is not None:
        label = _season_exclusion(store, movie, season, ExclusionKind.KEEP, reason)
        typer.echo(f"Keep rule added for {label}.")
        return
    found = _resolve(store, movie)
    store.add_exclusion(found.jellyfin_item_id, ExclusionKind.KEEP, reason)
    typer.echo(f"Keep rule added for {found.title} ({found.year}) [{found.jellyfin_item_id}].")


@app.command()
def snooze(
    movie: Annotated[str, typer.Argument(help="Jellyfin item ID or exact title.")],
    until: Annotated[str | None, typer.Option(help="Protect until this date (YYYY-MM-DD).")] = None,
    days: Annotated[int | None, typer.Option(help="Protect for this many days from now.")] = None,
    reason: Annotated[str | None, typer.Option(help="Why.")] = None,
    season: Annotated[int | None, typer.Option(help=SEASON_HELP)] = None,
    db: Annotated[Path, typer.Option(help="SQLite database written by jft scan.")] = DEFAULT_DB,
) -> None:
    """Protect a movie (or a season) until a date. Toolkit state only."""
    if (until is None) == (days is None):
        typer.echo("Give exactly one of --until YYYY-MM-DD or --days N.", err=True)
        raise typer.Exit(2)
    if days is not None:
        expires = datetime.now(UTC) + timedelta(days=days)
    else:
        try:
            expires = datetime.fromisoformat(until).replace(tzinfo=UTC)
        except ValueError:
            typer.echo(f"--until must be YYYY-MM-DD, got {until!r}.", err=True)
            raise typer.Exit(2) from None
    store = _open_store(db)
    if season is not None:
        label = _season_exclusion(store, movie, season, ExclusionKind.SNOOZE, reason, expires)
        typer.echo(f"Snoozed {label} until {expires.date().isoformat()}.")
        return
    found = _resolve(store, movie)
    store.add_exclusion(found.jellyfin_item_id, ExclusionKind.SNOOZE, reason, expires)
    typer.echo(f"Snoozed {found.title} ({found.year}) until {expires.date().isoformat()}.")


@app.command()
def unkeep(
    movie: Annotated[str, typer.Argument(help="Jellyfin item ID or exact title.")],
    season: Annotated[int | None, typer.Option(help=SEASON_HELP)] = None,
    db: Annotated[Path, typer.Option(help="SQLite database written by jft scan.")] = DEFAULT_DB,
) -> None:
    """Remove every active keep rule and snooze for a movie or season (kept in history)."""
    store = _open_store(db)
    if season is not None:
        found = _resolve_series(store, movie)
        try:
            n = store.remove_season_exclusions(found.jellyfin_id, season)
        except ValueError as e:
            typer.echo(str(e), err=True)
            raise typer.Exit(2) from None
        typer.echo(f"Removed {n} exclusion(s) for {found.title} ({found.year}) season {season}.")
        return
    found = _resolve(store, movie)
    n = store.remove_exclusions(found.jellyfin_item_id)
    typer.echo(f"Removed {n} exclusion(s) for {found.title} ({found.year}).")


def _tag_names(policy: Policy) -> set[str]:
    return {policy.radarr_deletion_tag, policy.radarr_transcode_tag}


def _fresh_radarr(clients: list[RadarrClient]):
    """Ask Radarr for the tags as they are right now; hand edits must be seen."""
    try:
        return fetch_radarr(clients, progress=lambda line: typer.echo(line, err=True))
    finally:
        pass  # clients stay open for the writes that follow


def _require_fresh_scan(ctx, policy: Policy) -> None:
    age = datetime.now(UTC) - ctx.scan_fetched_at
    if age > timedelta(hours=policy.max_evidence_age_hours):
        typer.echo(
            f"The latest scan is {age.total_seconds() / 3600:.1f} h old, more than "
            f"max_evidence_age_hours ({policy.max_evidence_age_hours}); run `jft scan` first.",
            err=True,
        )
        raise typer.Exit(1)


ALLOW_PARTIAL_HELP = (
    "Proceed although some users' requests failed in the latest scan. "
    "Undecided items are left as they are either way."
)


def _require_complete_scan(ctx, what: str, proceed_anyway: bool) -> None:
    """Refuse to sync a server from a scan with coverage gaps (decision 0018): after the
    DNS dropout of 28 Nov 2026 most seasons were undecided, and a sync run from that
    would have emptied the shows out of Leaving Soon."""
    if ctx.scan_status == "complete":
        return
    note = (
        f"The latest {what} scan (#{ctx.scan_id}) is {ctx.scan_status}: some users' requests "
        "failed, so many findings are undecided."
    )
    if proceed_anyway:
        typer.echo(f"Warning: {note}", err=True)
        return
    typer.echo(f"{note} Run `jft scan` again, or pass --allow-partial to proceed.", err=True)
    raise typer.Exit(1)


def _confirm(plan_lines: list[str], changes: int, yes: bool, where: str = "Radarr") -> None:
    for line in plan_lines:
        typer.echo(line)
    if yes:
        return
    if not typer.confirm(f"Apply these {changes} change(s) in {where}?", default=False):
        typer.echo("Nothing changed.", err=True)
        raise typer.Exit(1)


def _sonarr_for_marks(loaded: Policy) -> SonarrClient:
    client = _sonarr_client(writable_tags={loaded.sonarr_deletion_tag})
    if client is None:
        typer.echo("No Sonarr instance configured (see .env.example).", err=True)
        raise typer.Exit(2)
    return client


def _fresh_sonarr(client: SonarrClient) -> tuple[list[dict], dict[int, str]]:
    """Series and tags as Sonarr reports them right now; hand edits must be seen."""
    try:
        return client.series_raw(), client.tags()
    except SonarrError as e:
        typer.echo(f"Sonarr: {e}", err=True)
        raise typer.Exit(1) from None


def _mark_seasons(
    names: list[str] | None,
    dry_run: bool,
    yes: bool,
    remonitor: bool,
    db: Path,
    policy: Path,
    allow_partial: bool = False,
) -> None:
    store = _open_store(db)
    loaded, ctx, findings = _evaluate_seasons(db, policy, store)
    _require_fresh_scan(ctx, loaded)
    _require_complete_scan(ctx, "shows", allow_partial or dry_run)
    only: set[int] | None = None
    if names:
        wanted = {_resolve_series(store, n).jellyfin_id for n in names}
        only = {f.sonarr_id for f in findings if f.series_jellyfin_id in wanted and f.sonarr_id}
    client = _sonarr_for_marks(loaded)
    try:
        fresh, tag_names = _fresh_sonarr(client)
        plan = marks.plan_seasons(
            findings=findings,
            fresh=fresh,
            tag_names=tag_names,
            policy=loaded,
            journal=store.season_journal_state(),
            only_series=only,
            remonitor=remonitor,
        )
        lines = marks.describe(plan, findings)
        if dry_run or plan.empty:
            for line in lines:
                typer.echo(line)
            if dry_run and not plan.empty:
                typer.echo("Dry run: nothing changed.", err=True)
            return
        _confirm(lines, plan.changes, yes, where="Sonarr")
        result = marks.apply_plan(plan, client, store, findings, ctx.scan_id)
    finally:
        client.close()
    typer.echo(
        f"Sonarr:    {result.unmonitored} season(s) unmonitored, {result.monitored} re-monitored, "
        f"{result.tags_added} tag(s) added, {result.tags_removed} removed, {result.failed} "
        f"failed; journalled in {db}"
    )
    if result.failed:
        raise typer.Exit(1)


def _unmark_seasons(
    names: list[str] | None, dry_run: bool, yes: bool, db: Path, policy: Path
) -> None:
    store = _open_store(db)
    loaded = _policy(policy)
    only: set[int] | None = None
    if names:
        _, _, findings = _evaluate_seasons(db, policy, store)
        wanted = {_resolve_series(store, n).jellyfin_id for n in names}
        only = {f.sonarr_id for f in findings if f.series_jellyfin_id in wanted and f.sonarr_id}
    client = _sonarr_for_marks(loaded)
    try:
        fresh, tag_names = _fresh_sonarr(client)
        plan = marks.plan_unmark_seasons(
            fresh=fresh,
            tag_names=tag_names,
            policy=loaded,
            journal=store.season_journal_state(),
            only_series=only,
        )
        lines = marks.describe(plan, [])
        if dry_run or plan.empty:
            for line in lines:
                typer.echo(line)
            return
        _confirm(lines, plan.changes, yes, where="Sonarr")
        result = marks.apply_plan(plan, client, store, [], None)
    finally:
        client.close()
    typer.echo(
        f"Sonarr:    {result.monitored} season(s) re-monitored, {result.tags_removed} tag(s) "
        f"removed, {result.failed} failed"
    )
    if result.failed:
        raise typer.Exit(1)


@app.command()
def mark(
    movies: Annotated[
        list[str] | None,
        typer.Argument(help="Only these movies (Jellyfin ID or exact title). Default: all."),
    ] = None,
    tag: Annotated[str, typer.Option(help="deletion (default) or transcode.")] = "deletion",
    instance: Annotated[
        str | None, typer.Option(help="Only this Radarr instance (hd / 4k).")
    ] = None,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Show the plan; change nothing.")
    ] = False,
    yes: Annotated[bool, typer.Option("--yes", help="Skip the confirmation prompt.")] = False,
    replace: Annotated[
        bool, typer.Option("--replace", help="Swap the other disposition tag when present.")
    ] = False,
    kind: Annotated[
        ReportKind, typer.Option("--kind", help="movies (Radarr tags) or seasons (Sonarr).")
    ] = ReportKind.MOVIES,
    remonitor: Annotated[
        bool,
        typer.Option(
            "--remonitor/--no-remonitor",
            help="seasons: also re-monitor marked seasons that no longer qualify.",
        ),
    ] = True,
    allow_partial: Annotated[
        bool, typer.Option("--allow-partial", help=ALLOW_PARTIAL_HELP)
    ] = False,
    db: Annotated[Path, typer.Option(help="SQLite database written by jft scan.")] = DEFAULT_DB,
    policy: Annotated[Path, typer.Option(help="Path to the cleanup policy file.")] = DEFAULT_POLICY,
) -> None:
    """Reconcile the deletion marks in Radarr (tags) or Sonarr (season monitoring) with the
    current findings.

    The toolkit's only writes. Adds the mark to every current candidate and removes it from
    items that no longer qualify, after one confirmation per batch. Never deletes anything.
    """
    if kind is ReportKind.SEASONS:
        if tag != "deletion":
            typer.echo("Seasons carry only the deletion mark in V0.2.", err=True)
            raise typer.Exit(2)
        _mark_seasons(movies, dry_run, yes, remonitor, db, policy, allow_partial)
        return
    store = _open_store(db)
    loaded, ctx, findings = _evaluate(db, policy, store)
    names = _tag_names(loaded)
    if tag not in names:
        typer.echo(f"--tag must be one of {sorted(names)}.", err=True)
        raise typer.Exit(2)
    _require_fresh_scan(ctx, loaded)
    _require_complete_scan(ctx, "movie", allow_partial or dry_run)
    clients = _radarr_clients(writable_tags=names)
    if not clients:
        typer.echo("No Radarr instance configured (see .env.example).", err=True)
        raise typer.Exit(2)
    only_items = {_resolve(store, m).jellyfin_item_id for m in movies} if movies else None
    if tag == loaded.radarr_transcode_tag and only_items is None:
        typer.echo(
            "The transcode tag has no automatic candidates yet (that is the Compression Lab); "
            "name the movies to tag.",
            err=True,
        )
        raise typer.Exit(2)

    rows = store.radarr_rows()
    try:
        fresh = _fresh_radarr(clients)
        override = None
        if tag == loaded.radarr_transcode_tag:
            override = {
                (r.instance, r.radarr_id)
                for r in rows
                if r.movie and r.movie.jellyfin_item_id in only_items and r.has_file
            }
        plan = plan_tags(
            tag=tag,
            findings=findings,
            rows=rows,
            fresh=fresh,
            policy=loaded,
            only_instance=instance,
            only_items=only_items,
            replace=replace,
            desired_override=override,
        )
        lines = describe(plan, findings)
        if plan.conflicts:
            for line in lines:
                typer.echo(line)
            raise typer.Exit(1)
        if dry_run or plan.empty:
            for line in lines:
                typer.echo(line)
            if dry_run and not plan.empty:
                typer.echo("Dry run: nothing changed.", err=True)
            return
        _confirm(lines, len(plan.adds) + len(plan.removes) + len(plan.replaces), yes)
        result = apply_plan(plan, {c.name: c for c in clients}, store, findings, ctx.scan_id)
    finally:
        for c in clients:
            c.close()
    typer.echo(
        f"Radarr:    {result.added} tag(s) added, {result.removed} removed, "
        f"{result.failed} failed; journalled in {db}"
    )
    if result.failed:
        raise typer.Exit(1)


@app.command()
def unmark(
    movies: Annotated[
        list[str] | None,
        typer.Argument(help="Only these movies (Jellyfin ID or exact title). Default: all."),
    ] = None,
    tag: Annotated[str, typer.Option(help="deletion (default) or transcode.")] = "deletion",
    instance: Annotated[
        str | None, typer.Option(help="Only this Radarr instance (hd / 4k).")
    ] = None,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Show the plan; change nothing.")
    ] = False,
    yes: Annotated[bool, typer.Option("--yes", help="Skip the confirmation prompt.")] = False,
    kind: Annotated[
        ReportKind, typer.Option("--kind", help="movies (Radarr tags) or seasons (Sonarr).")
    ] = ReportKind.MOVIES,
    db: Annotated[Path, typer.Option(help="SQLite database written by jft scan.")] = DEFAULT_DB,
    policy: Annotated[Path, typer.Option(help="Path to the cleanup policy file.")] = DEFAULT_POLICY,
) -> None:
    """Remove a disposition tag from every row that carries it (or from the named movies).

    With --kind seasons: re-monitor every season the toolkit unmonitored and drop the
    deletion tags it added; the owner's own marks stay.
    """
    if kind is ReportKind.SEASONS:
        _unmark_seasons(movies, dry_run, yes, db, policy)
        return
    store = _open_store(db)
    loaded = _policy(policy)
    names = _tag_names(loaded)
    if tag not in names:
        typer.echo(f"--tag must be one of {sorted(names)}.", err=True)
        raise typer.Exit(2)
    clients = _radarr_clients(writable_tags=names)
    if not clients:
        typer.echo("No Radarr instance configured (see .env.example).", err=True)
        raise typer.Exit(2)
    only_items = {_resolve(store, m).jellyfin_item_id for m in movies} if movies else None
    try:
        fresh = _fresh_radarr(clients)
        plan = plan_unmark(
            tag=tag,
            rows=store.radarr_rows(),
            fresh=fresh,
            only_instance=instance,
            only_items=only_items,
        )
        lines = describe(plan, [])
        if dry_run or plan.empty:
            for line in lines:
                typer.echo(line)
            return
        _confirm(lines, len(plan.removes), yes)
        result = apply_plan(plan, {c.name: c for c in clients}, store, [], None)
    finally:
        for c in clients:
            c.close()
    typer.echo(f"Radarr:    {result.removed} tag(s) removed, {result.failed} failed")
    if result.failed:
        raise typer.Exit(1)


@app.command()
def collection(
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Show the plan; change nothing.")
    ] = False,
    yes: Annotated[bool, typer.Option("--yes", help="Skip the confirmation prompt.")] = False,
    log: Annotated[
        bool, typer.Option("--log", help="Show the journal of collection changes instead.")
    ] = False,
    limit: Annotated[int, typer.Option(help="How many journal rows to show with --log.")] = 30,
    allow_partial: Annotated[
        bool, typer.Option("--allow-partial", help=ALLOW_PARTIAL_HELP)
    ] = False,
    db: Annotated[Path, typer.Option(help="SQLite database written by jft scan.")] = DEFAULT_DB,
    policy: Annotated[Path, typer.Option(help="Path to the cleanup policy file.")] = DEFAULT_POLICY,
) -> None:
    """Keep the Leaving Soon collection in Jellyfin in step with the current candidates.

    The toolkit's only Jellyfin write: collection membership, after one confirmation.
    Every movie and season the rules make a candidate goes in; everything else comes out.
    """
    store = _open_store(db)
    if log:
        rows = store.collection_actions(limit)
        if not rows:
            typer.echo("No collection changes recorded.")
            return
        for a in rows:
            status = "ok" if a.ok else f"FAILED: {a.error}"
            typer.echo(
                f"{a.created_at.isoformat(timespec='minutes')}  {a.action:<7} "
                f"[{a.kind}] {a.title}  {status}"
            )
        return
    loaded = _policy(policy)
    name = loaded.jellyfin_leaving_soon_collection
    if not name:
        typer.echo("jellyfin_leaving_soon_collection is null in the policy; nothing to do.")
        raise typer.Exit(2)
    # The collection is a warning: judged with every window shortened, so it shows what the
    # marks will find `leaving_soon_warning_months` from now.
    ahead = jf_collection.warning_policy(loaded)
    _, ctx, movie_findings = _evaluate_with(db, ahead, store)
    _require_fresh_scan(ctx, loaded)
    _require_complete_scan(ctx, "movie", allow_partial or dry_run)
    season_findings = []
    sctx, sfacts = load_season_facts(store, ahead, datetime.now(UTC))
    if sctx.scan_id is not None:
        _require_complete_scan(sctx, "shows", allow_partial or dry_run)
        season_findings = evaluate_seasons(sfacts, sctx, ahead)
    desired = jf_collection.desired_items(movie_findings, season_findings, ahead)
    undecided = jf_collection.undecided_items(movie_findings, season_findings)
    if loaded.leaving_soon_warning_months:
        typer.echo(
            f"Judged {loaded.leaving_soon_warning_months} month(s) ahead of the marks "
            f"({ahead.inactivity_months}-month window, "
            f"{ahead.unwatched_grace_months}-month grace).",
            err=True,
        )

    with _client(writable_collection=name) as client:
        try:
            collection_id = client.find_collection(name)
            current = (
                {
                    i.id: i.name
                    for i in client.collection_items(collection_id, client.admin_user_id())
                }
                if collection_id
                else {}
            )
        except JellyfinError as e:
            typer.echo(f"Jellyfin: {e}", err=True)
            raise typer.Exit(1) from None
        plan = jf_collection.plan_collection(
            name=name,
            collection_id=collection_id,
            current=current,
            desired=desired,
            undecided=undecided,
        )
        lines = jf_collection.describe(plan)
        if dry_run or plan.empty:
            for line in lines:
                typer.echo(line)
            if dry_run and not plan.empty:
                typer.echo("Dry run: nothing changed.", err=True)
            return
        _confirm(lines, plan.changes, yes, where="Jellyfin")
        result = jf_collection.apply_plan(plan, client, store, ctx.scan_id)
    typer.echo(
        f"Jellyfin:  '{name}'{' created, ' if result.created else ': '}{result.added} item(s) "
        f"added, {result.removed} removed, {result.failed} failed; journalled in {db}"
    )
    if result.failed:
        raise typer.Exit(1)


@app.command(name="tag-log")
def tag_log(
    limit: Annotated[int, typer.Option(help="How many journal rows to show.")] = 30,
    kind: Annotated[
        ReportKind, typer.Option("--kind", help="movies (Radarr) or seasons (Sonarr).")
    ] = ReportKind.MOVIES,
    db: Annotated[Path, typer.Option(help="SQLite database written by jft scan.")] = DEFAULT_DB,
) -> None:
    """Show the journal of every change the toolkit made in Radarr or Sonarr."""
    store = _open_store(db)
    if kind is ReportKind.SEASONS:
        rows = store.season_actions(limit)
        if not rows:
            typer.echo("No Sonarr actions recorded.")
            return
        for a in rows:
            status = "ok" if a.ok else f"FAILED: {a.error}"
            where = f"S{a.season_number:02d}" if a.season_number is not None else f"'{a.tag}'"
            typer.echo(
                f"{a.created_at.isoformat(timespec='minutes')}  {a.action:<11} {a.title} {where}"
                f"  ({a.category or '-'})  {status}"
            )
        return
    rows = store.tag_actions(limit)
    if not rows:
        typer.echo("No tag actions recorded.")
        return
    for a in rows:
        status = "ok" if a.ok else f"FAILED: {a.error}"
        typer.echo(
            f"{a.created_at.isoformat(timespec='minutes')}  {a.action:<6} '{a.tag}'  "
            f"[{a.instance}] {a.title}  ({a.category or '-'})  {status}"
        )
