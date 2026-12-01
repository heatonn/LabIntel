"""Load everything the season rules need out of the database, as plain values.

The mirror of `jft.facts` for TV. One `SeasonFacts` per (series, season number), built from
the Jellyfin side (series, season, episodes, per-user episode states, favourites) and the
Sonarr side (files, sizes, airing dates, tags, votes). `jft.season_rules` is pure and never
touches the database; this module is the only bridge.

The unit is the season because that is what Sonarr monitors and what the owner acts on
(decision 0009). Per-user episode rows are folded into one `SeasonUserStateFact` per user:
how many episodes they played, whether any is part-watched, and when they last played one.
The rules apply the "three episodes before it counts" threshold to those numbers.
"""

from collections import defaultdict
from datetime import datetime

from dateutil.relativedelta import relativedelta
from pydantic import BaseModel, Field
from sqlalchemy import select

from jft.config import Policy
from jft.db.schema import (
    Episode,
    Library,
    ScanRun,
    Season,
    SeasonExclusion,
    Series,
    SeriesLibrary,
    ShowsRun,
    SonarrSeason,
    SonarrSeries,
    User,
    UserEpisodeState,
    UserSeriesState,
)
from jft.db.store import Store
from jft.facts import EvidenceContext, ExclusionFact, scope_users, watchlist_users, watchlists


class SeasonUserStateFact(BaseModel):
    user_id: str  # Jellyfin ID
    user_name: str
    episodes_played: int  # episodes with played=True or a play count
    episodes_in_progress: int  # episodes with a resume position
    last_played_at: datetime | None  # latest across the season's episodes
    undated_plays: int  # played episodes with no LastPlayedDate (a doubt, as for movies)
    is_favorite: bool  # the series is favourited (Jellyfin has no season favourite)
    # Actively watching this season: latest play inside the window and at least
    # `active_min_episodes_played` played (or a resume position, dated inside the window or
    # undated). Decision 0016.
    is_active: bool = False


class SonarrSeriesFact(BaseModel):
    sonarr_id: int
    matched_by: str | None
    status: str | None
    ended: bool
    monitored: bool
    tags: list[str] = Field(default_factory=list)
    votes: int | None = None
    rating: float | None = None


class SonarrSeasonFact(BaseModel):
    monitored: bool
    episode_count: int  # episodes Sonarr knows of (aired)
    total_episode_count: int
    episode_file_count: int
    size_on_disk: int
    previous_airing: datetime | None
    next_airing: datetime | None
    earliest_file_added_at: datetime | None
    latest_file_added_at: datetime | None
    files_observed: bool


class SeasonFacts(BaseModel):
    series_jellyfin_id: str | None  # None when only Sonarr knows the season
    series_title: str
    year: int | None
    season_number: int | None
    season_jellyfin_id: str | None
    library_names: list[str]
    first_seen_at: datetime | None  # when the toolkit first saw the series in Jellyfin
    series_missing_since: datetime | None
    season_missing_since: datetime | None
    episode_count: int  # Jellyfin episodes present in the season
    latest_premiere: datetime | None  # latest premiere date among those episodes
    series_first_season: int | None  # lowest non-special season number the series has
    series_last_season: int | None  # highest
    # The show as a unit (decision 0016): seasons with an actively watching user (specials
    # included), and the newest season's earliest file import, for the show-level grace.
    series_active_seasons: list[int] = Field(default_factory=list)
    series_latest_added: datetime | None = None
    # Names of the policy's protect_watchlist_users with the series, this season or one of
    # its episodes on their watchlist (decision 0019).
    watchlisted_by: list[str] = Field(default_factory=list)
    states: list[SeasonUserStateFact]  # in-scope users with any row in the season
    users_checked: list[str]
    users_failed: list[str]
    exclusions: list[ExclusionFact] = Field(default_factory=list)  # season keep/snooze (M4)
    sonarr_series: SonarrSeriesFact | None = None
    sonarr_season: SonarrSeasonFact | None = None


def _latest_shows_run(s) -> tuple[ScanRun | None, ShowsRun | None]:
    row = s.execute(
        select(ScanRun, ShowsRun)
        .join(ShowsRun, ShowsRun.scan_id == ScanRun.id)
        .where(ShowsRun.status.in_(["complete", "partial"]))
        .order_by(ScanRun.id.desc())
        .limit(1)
    ).first()
    return (row[0], row[1]) if row else (None, None)


def load_season_facts(
    store: Store, policy: Policy, eval_time: datetime
) -> tuple[EvidenceContext, list[SeasonFacts]]:
    with store.session() as s:
        scan, run = _latest_shows_run(s)
        users = s.scalars(select(User)).all()
        in_scope_ids, excluded, missing = scope_users(users, policy)
        ctx = EvidenceContext(
            eval_time=eval_time,
            scan_id=scan.id if scan else None,
            scan_status=run.status if run else None,
            scan_fetched_at=run.fetched_at if run else None,
            in_scope_users=sorted(in_scope_ids),
            excluded_users=excluded,
            missing_users=missing,
        )
        coverage: dict[tuple[str, str], str] = {}
        for c in (run.coverage if run else None) or []:
            coverage[(c["user_id"], c["library_id"])] = c["status"]

        libraries = {lib.id: lib for lib in s.scalars(select(Library)).all()}
        user_by_dbid = {u.id: u for u in users}
        links: dict[int, list[int]] = defaultdict(list)
        for sl in s.scalars(select(SeriesLibrary)).all():
            links[sl.series_id].append(sl.library_id)

        # Jellyfin side, grouped by (series db id, season number).
        series_rows = {row.id: row for row in s.scalars(select(Series).order_by(Series.id)).all()}
        seasons: dict[tuple[int, int | None], Season] = {}
        for season in s.scalars(select(Season)).all():
            seasons[(season.series_id, season.season_number)] = season
        episodes: dict[tuple[int, int | None], list[Episode]] = defaultdict(list)
        episode_key: dict[int, tuple[int, int | None]] = {}
        for ep in s.scalars(select(Episode).where(Episode.missing_since.is_(None))).all():
            key = (ep.series_id, ep.season_number)
            episodes[key].append(ep)
            episode_key[ep.id] = key
        favorites: dict[int, set[int]] = defaultdict(set)  # series db id -> user db ids
        for st in s.scalars(select(UserSeriesState).where(UserSeriesState.is_favorite)).all():
            favorites[st.series_id].add(st.user_id)
        exclusions: dict[int, list[SeasonExclusion]] = defaultdict(list)  # season db id
        for ex in s.scalars(
            select(SeasonExclusion).where(SeasonExclusion.removed_at.is_(None))
        ).all():
            exclusions[ex.season_id].append(ex)

        # One pass over the (large) episode-state table, folding rows per (season, user).
        per_user: dict[tuple[int, int | None], dict[int, dict]] = defaultdict(dict)
        for st in s.execute(
            select(
                UserEpisodeState.episode_id,
                UserEpisodeState.user_id,
                UserEpisodeState.played,
                UserEpisodeState.play_count,
                UserEpisodeState.resume_ticks,
                UserEpisodeState.last_played_at,
            )
        ):
            key = episode_key.get(st.episode_id)
            user = user_by_dbid.get(st.user_id)
            if key is None or user is None or user.jellyfin_id not in in_scope_ids:
                continue
            agg = per_user[key].setdefault(
                st.user_id, {"played": 0, "resume": 0, "last": None, "undated": 0}
            )
            if st.played or st.play_count > 0:
                agg["played"] += 1
                if st.last_played_at is None:
                    agg["undated"] += 1
            if st.resume_ticks > 0:
                agg["resume"] += 1
            if st.last_played_at and (agg["last"] is None or st.last_played_at > agg["last"]):
                agg["last"] = st.last_played_at

        # Who is actively watching what (decision 0016): a user's latest play in the season
        # inside the window with enough episodes played, or a resume position (dated inside
        # the window, or undated: the safe reading).
        cutoff = eval_time - relativedelta(months=policy.inactivity_months)

        def is_active(agg: dict) -> bool:
            last = agg["last"]
            resume = policy.protect_in_progress and agg["resume"] > 0
            if last is None:
                return resume
            if last < cutoff:
                return False
            return resume or agg["played"] >= policy.active_min_episodes_played

        active_by_series: dict[int, set[int]] = defaultdict(set)  # series db id -> numbers
        for (sid, num), rows in per_user.items():
            if num is not None and any(is_active(agg) for agg in rows.values()):
                active_by_series[sid].add(num)

        # Sonarr side, keyed the same way through the series match.
        sonarr_by_series: dict[int, SonarrSeries] = {}
        for ss in s.scalars(
            select(SonarrSeries).where(
                SonarrSeries.series_id.is_not(None), SonarrSeries.missing_since.is_(None)
            )
        ).all():
            sonarr_by_series[ss.series_id] = ss
        sonarr_seasons: dict[tuple[int, int], SonarrSeason] = {}
        latest_added: dict[int, datetime] = {}  # series db id -> newest season's first import
        for ss in sonarr_by_series.values():
            for se in ss.seasons:
                if se.missing_since is None:
                    sonarr_seasons[(ss.series_id, se.season_number)] = se
                    if se.files_observed and se.earliest_file_added_at and se.episode_file_count:
                        prev = latest_added.get(ss.series_id)
                        if prev is None or se.earliest_file_added_at > prev:
                            latest_added[ss.series_id] = se.earliest_file_added_at

        # Watchlists of the users the policy names. A series on a watchlist covers every
        # season; a season or an episode covers its own season.
        watched = watchlists(s, watchlist_users(users, policy))
        watch_series: dict[int, set[str]] = defaultdict(set)
        watch_season: dict[tuple[int, int | None], set[str]] = defaultdict(set)
        if watched:
            for row in series_rows.values():
                watch_series[row.id] |= watched.get(row.jellyfin_id, set())
            for key, row in seasons.items():
                watch_season[key] |= watched.get(row.jellyfin_id, set())
            for key, eps_ in episodes.items():
                for ep in eps_:
                    watch_season[key] |= watched.get(ep.jellyfin_id, set())

        # The universe: every Jellyfin season, plus Sonarr seasons with files that Jellyfin
        # has no season item for (none on the real server, but the rules should see them).
        keys: set[tuple[int, int | None]] = set(seasons) | set(episodes)
        for (sid, num), se in sonarr_seasons.items():
            if se.episode_file_count > 0:
                keys.add((sid, num))

        facts: list[SeasonFacts] = []
        for sid, num in sorted(keys, key=lambda k: (k[0], -1 if k[1] is None else k[1])):
            series = series_rows.get(sid)
            if series is None:
                continue
            lib_ids = links.get(sid, [])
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
            season = seasons.get((sid, num))
            eps = episodes.get((sid, num), [])
            premieres = [e.premiere_date for e in eps if e.premiere_date]
            ss = sonarr_by_series.get(sid)
            se = sonarr_seasons.get((sid, num)) if num is not None else None
            numbers = (
                [n for (s2, n) in sonarr_seasons if s2 == sid and n > 0]
                if ss is not None
                else [n for (s2, n) in seasons if s2 == sid and n is not None and n > 0]
            )
            fans = favorites.get(sid, set())
            states = []
            user_rows = dict(per_user.get((sid, num), {}))
            for udb in fans:
                user_rows.setdefault(udb, {"played": 0, "resume": 0, "last": None, "undated": 0})
            for udb, agg in user_rows.items():
                user = user_by_dbid[udb]
                if user.jellyfin_id not in in_scope_ids:
                    continue
                states.append(
                    SeasonUserStateFact(
                        user_id=user.jellyfin_id,
                        user_name=user.name,
                        episodes_played=agg["played"],
                        episodes_in_progress=agg["resume"],
                        last_played_at=agg["last"],
                        undated_plays=agg["undated"],
                        is_favorite=udb in fans,
                        is_active=is_active(agg),
                    )
                )
            states.sort(key=lambda st: st.user_id)
            facts.append(
                SeasonFacts(
                    series_jellyfin_id=series.jellyfin_id,
                    series_title=series.title,
                    year=series.year,
                    season_number=num,
                    season_jellyfin_id=season.jellyfin_id if season else None,
                    library_names=[libraries[i].name for i in lib_ids if i in libraries],
                    first_seen_at=series.first_seen_at,
                    series_missing_since=series.missing_since,
                    season_missing_since=season.missing_since if season else None,
                    episode_count=len(eps),
                    latest_premiere=max(premieres) if premieres else None,
                    series_first_season=min(numbers) if numbers else None,
                    series_last_season=max(numbers) if numbers else None,
                    series_active_seasons=sorted(active_by_series.get(sid, set())),
                    series_latest_added=latest_added.get(sid, series.first_seen_at),
                    watchlisted_by=sorted(watch_series[sid] | watch_season[(sid, num)]),
                    states=states,
                    users_checked=sorted(checked),
                    users_failed=sorted(failed),
                    exclusions=[
                        ExclusionFact(
                            kind=ex.kind,
                            reason=ex.reason,
                            created_at=ex.created_at,
                            expires_at=ex.expires_at,
                        )
                        for ex in (exclusions.get(season.id, []) if season else [])
                    ],
                    sonarr_series=SonarrSeriesFact(
                        sonarr_id=ss.sonarr_id,
                        matched_by=ss.matched_by,
                        status=ss.status,
                        ended=ss.ended,
                        monitored=ss.monitored,
                        tags=list(ss.tags or []),
                        votes=ss.votes,
                        rating=ss.rating,
                    )
                    if ss
                    else None,
                    sonarr_season=SonarrSeasonFact(
                        monitored=se.monitored,
                        episode_count=se.episode_count,
                        total_episode_count=se.total_episode_count,
                        episode_file_count=se.episode_file_count,
                        size_on_disk=se.size_on_disk,
                        previous_airing=se.previous_airing,
                        next_airing=se.next_airing,
                        earliest_file_added_at=se.earliest_file_added_at,
                        latest_file_added_at=se.latest_file_added_at,
                        files_observed=se.files_observed,
                    )
                    if se
                    else None,
                )
            )
        return ctx, facts
