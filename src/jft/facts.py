"""Load everything the rules need about each movie out of the database, as plain values.

`jft.rules` is pure: it never touches the database. This module is the only bridge.
Every fact carries its provenance (which scan, which users were actually checked) so a
finding can explain itself.
"""

from datetime import datetime

from pydantic import BaseModel, Field
from sqlalchemy import select

from jft.config import Policy
from jft.db.schema import (
    Exclusion,
    Library,
    Movie,
    MovieLibrary,
    RadarrMovie,
    ScanRun,
    ScanStatus,
    User,
    UserItemState,
    WatchlistItem,
)
from jft.db.store import Store


class UserStateFact(BaseModel):
    user_id: str  # Jellyfin ID
    user_name: str
    played: bool
    play_count: int
    is_favorite: bool
    resume_ticks: int
    last_played_at: datetime | None
    observed_scan_id: int


class ExclusionFact(BaseModel):
    kind: str  # keep / snooze
    reason: str | None
    created_at: datetime
    expires_at: datetime | None


class RadarrFact(BaseModel):
    instance: str
    has_file: bool
    file_added_at: datetime | None
    added_at: datetime | None
    file_size: int | None
    resolution: int | None
    matched_by: str | None
    tags: list[str] = Field(default_factory=list)
    popularity: float | None = None
    tmdb_votes: int | None = None
    imdb_votes: int | None = None


class SourceFact(BaseModel):
    path: str | None
    size_bytes: int | None
    height: int | None


class MovieFacts(BaseModel):
    jellyfin_item_id: str
    title: str
    year: int | None
    date_created: datetime | None
    first_seen_at: datetime
    missing_since: datetime | None
    library_names: list[str]
    sources: list[SourceFact]
    states: list[UserStateFact]  # in-scope users only
    users_checked: list[str]  # in-scope users whose request for one of its libraries was ok
    users_failed: list[str]  # in-scope users whose request for one of its libraries failed
    exclusions: list[ExclusionFact]  # active or expired, never removed ones
    radarr: list[RadarrFact]
    # Names of the policy's protect_watchlist_users who have this on their watchlist.
    watchlisted_by: list[str] = Field(default_factory=list)


class EvidenceContext(BaseModel):
    eval_time: datetime
    scan_id: int | None
    scan_status: str | None
    scan_fetched_at: datetime | None
    in_scope_users: list[str]  # Jellyfin IDs the policy counts
    excluded_users: list[str] = Field(default_factory=list)  # excluded by policy.user_scope
    missing_users: list[str] = Field(default_factory=list)  # gone from the server


def scope_users(users: list[User], policy: Policy) -> tuple[set[str], list[str], list[str]]:
    """Split the users table by the policy: (in-scope IDs, excluded by policy, gone)."""
    present = [u for u in users if u.missing_since is None]
    if policy.user_scope == "all":
        in_scope = {u.jellyfin_id for u in present}
    else:
        wanted = set(policy.user_scope)
        in_scope = {u.jellyfin_id for u in present if u.jellyfin_id in wanted}
    excluded = sorted(u.jellyfin_id for u in present if u.jellyfin_id not in in_scope)
    missing = sorted(u.jellyfin_id for u in users if u.missing_since is not None)
    return in_scope, excluded, missing


def is_named(names: list[str], user_id: str, user_name: str) -> bool:
    """Does a policy list of usernames (any case) or Jellyfin user ids name this user?"""
    wanted = {n.strip().lower() for n in names}
    return user_name.lower() in wanted or user_id.lower() in wanted


def watchlist_users(users: list[User], policy: Policy) -> dict[int, str]:
    """The users the policy names in protect_watchlist_users, as database id -> name.
    Matched on username (any case) or Jellyfin user id; a user gone from the server no
    longer counts."""
    wanted = {n.strip().lower() for n in policy.protect_watchlist_users}
    return {
        u.id: u.name
        for u in users
        if u.missing_since is None and (u.name.lower() in wanted or u.jellyfin_id.lower() in wanted)
    }


def watchlists(s, named: dict[int, str]) -> dict[str, set[str]]:
    """Jellyfin item id -> names of the named users who have it on their watchlist."""
    found: dict[str, set[str]] = {}
    if not named:
        return found
    for w in s.scalars(select(WatchlistItem).where(WatchlistItem.user_id.in_(named))).all():
        found.setdefault(w.jellyfin_item_id, set()).add(named[w.user_id])
    return found


def load_facts(
    store: Store, policy: Policy, eval_time: datetime
) -> tuple[EvidenceContext, list[MovieFacts]]:
    with store.session() as s:
        scan = s.scalar(
            select(ScanRun)
            .where(ScanRun.status.in_([ScanStatus.COMPLETE, ScanStatus.PARTIAL]))
            .order_by(ScanRun.id.desc())
            .limit(1)
        )
        users = s.scalars(select(User)).all()
        in_scope_ids, excluded, missing = scope_users(users, policy)
        ctx = EvidenceContext(
            eval_time=eval_time,
            scan_id=scan.id if scan else None,
            scan_status=scan.status if scan else None,
            scan_fetched_at=scan.fetched_at if scan else None,
            in_scope_users=sorted(in_scope_ids),
            excluded_users=excluded,
            missing_users=missing,
        )

        # Coverage from the latest usable scan: (user_jid, library_jid) -> status
        coverage: dict[tuple[str, str], str] = {}
        if scan is not None:
            for c in scan.coverage or []:
                coverage[(c["user_id"], c["library_id"])] = c["status"]

        libraries = {lib.id: lib for lib in s.scalars(select(Library)).all()}
        links: dict[int, list[int]] = {}
        for ml in s.scalars(select(MovieLibrary)).all():
            links.setdefault(ml.movie_id, []).append(ml.library_id)
        user_by_dbid = {u.id: u for u in users}
        states: dict[int, list[UserItemState]] = {}
        for st in s.scalars(select(UserItemState)).all():
            states.setdefault(st.movie_id, []).append(st)
        exclusions: dict[int, list[Exclusion]] = {}
        for ex in s.scalars(select(Exclusion).where(Exclusion.removed_at.is_(None))).all():
            exclusions.setdefault(ex.movie_id, []).append(ex)
        radarr: dict[int, list[RadarrMovie]] = {}
        for r in s.scalars(select(RadarrMovie).where(RadarrMovie.movie_id.is_not(None))).all():
            radarr.setdefault(r.movie_id, []).append(r)

        watched = watchlists(s, watchlist_users(users, policy))

        facts: list[MovieFacts] = []
        for movie in s.scalars(select(Movie).order_by(Movie.id)).all():
            lib_ids = links.get(movie.id, [])
            lib_jids = [libraries[i].jellyfin_id for i in lib_ids if i in libraries]
            checked: set[str] = set()
            failed: set[str] = set()
            for uid in in_scope_ids:
                for lj in lib_jids:
                    status = coverage.get((uid, lj))
                    if status == "ok":
                        checked.add(uid)
                    elif status == "failed":
                        failed.add(uid)
            facts.append(
                MovieFacts(
                    jellyfin_item_id=movie.jellyfin_item_id,
                    title=movie.title,
                    year=movie.year,
                    date_created=movie.date_created,
                    first_seen_at=movie.first_seen_at,
                    missing_since=movie.missing_since,
                    library_names=[libraries[i].name for i in lib_ids if i in libraries],
                    sources=[
                        SourceFact(path=ms.path, size_bytes=ms.size_bytes, height=ms.height)
                        for ms in movie.media_sources
                    ],
                    states=[
                        UserStateFact(
                            user_id=user_by_dbid[st.user_id].jellyfin_id,
                            user_name=user_by_dbid[st.user_id].name,
                            played=st.played,
                            play_count=st.play_count,
                            is_favorite=st.is_favorite,
                            resume_ticks=st.resume_ticks,
                            last_played_at=st.last_played_at,
                            observed_scan_id=st.scan_id,
                        )
                        for st in states.get(movie.id, [])
                        if user_by_dbid[st.user_id].jellyfin_id in in_scope_ids
                    ],
                    users_checked=sorted(checked),
                    users_failed=sorted(failed),
                    exclusions=[
                        ExclusionFact(
                            kind=ex.kind,
                            reason=ex.reason,
                            created_at=ex.created_at,
                            expires_at=ex.expires_at,
                        )
                        for ex in exclusions.get(movie.id, [])
                    ],
                    radarr=[
                        RadarrFact(
                            instance=r.instance,
                            has_file=r.has_file,
                            file_added_at=r.file_added_at,
                            added_at=r.added_at,
                            file_size=r.file_size,
                            resolution=r.resolution,
                            matched_by=r.matched_by,
                            tags=list(r.tags or []),
                            popularity=r.popularity,
                            tmdb_votes=r.tmdb_votes,
                            imdb_votes=r.imdb_votes,
                        )
                        for r in radarr.get(movie.id, [])
                    ],
                    watchlisted_by=sorted(watched.get(movie.jellyfin_item_id, ())),
                )
            )
        return ctx, facts
