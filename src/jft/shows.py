"""Fetch series, seasons and episodes with per-user watch state from Jellyfin's TV libraries.

Same evidence rules as the movie scan (`jft.scan`): coverage per user x library, a failed
request is a gap, timestamps to UTC with the raw string kept. Shape differences: three
item types; file sizes are not fetched here (Sonarr has them per season); the heavy
request is the episode list, done once per library with details and once per user without.
"""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field

from jft.jellyfin.client import (
    EPISODE_FIELDS,
    SERIES_FIELDS,
    JellyfinClient,
    JellyfinError,
    collect_movies,
)
from jft.jellyfin.models import MovieItem
from jft.scan import (
    CoverageRecord,
    CoverageStatus,
    LibraryRecord,
    select_libraries,
    show_libraries,
)
from jft.timeutil import parse_jellyfin_time


class SeriesRecord(BaseModel):
    jellyfin_id: str
    library_ids: list[str]
    title: str
    year: int | None
    provider_ids: dict[str, str | None]
    path: str | None
    date_created: datetime | None
    date_created_raw: str | None


class SeasonRecord(BaseModel):
    jellyfin_id: str
    series_jellyfin_id: str
    season_number: int | None
    name: str


class EpisodeRecord(BaseModel):
    jellyfin_id: str
    series_jellyfin_id: str
    season_jellyfin_id: str | None
    season_number: int | None
    episode_number: int | None
    name: str
    premiere_date: datetime | None
    date_created: datetime | None


class UserSeriesStateRecord(BaseModel):
    series_jellyfin_id: str
    user_id: str
    is_favorite: bool
    played_percentage: float | None
    unplayed_item_count: int | None


class UserEpisodeStateRecord(BaseModel):
    episode_jellyfin_id: str
    user_id: str
    played: bool
    play_count: int
    resume_ticks: int
    last_played_at: datetime | None
    last_played_raw: str | None


class ShowsSnapshot(BaseModel):
    fetched_at: datetime
    libraries: list[LibraryRecord]
    series: list[SeriesRecord]
    seasons: list[SeasonRecord]
    episodes: list[EpisodeRecord]
    series_states: list[UserSeriesStateRecord]
    episode_states: list[UserEpisodeStateRecord]
    coverage: list[CoverageRecord]
    warnings: list[str] = Field(default_factory=list)

    @property
    def complete(self) -> bool:
        return all(c.status is not CoverageStatus.FAILED for c in self.coverage)


class _CountMismatch(Exception):
    pass


def _collect(client: JellyfinClient, user_id: str, lib_id: str, item_type: str, fields: str | None):
    items, total = collect_movies(client.iter_items(user_id, lib_id, item_type, fields=fields))
    if len(items) != total:
        raise _CountMismatch(
            f"{item_type}: received {len(items)} unique items but server reported {total}"
        )
    return items


def fetch_shows(
    client: JellyfinClient,
    progress: Callable[[str], None] | None = None,
    *,
    libraries: Literal["all"] | list[str] = "all",
) -> ShowsSnapshot:
    """Fetch every TV library the policy names. Raises JellyfinError only for server-level
    failures (users, libraries); a failed user x library request is recorded as coverage."""

    def report(line: str) -> None:
        if progress is not None:
            progress(line)

    fetched_at = datetime.now(UTC)
    users = client.users()
    selected = show_libraries(select_libraries(client.virtual_folders(), libraries)[0])

    series: dict[str, SeriesRecord] = {}
    seasons: dict[str, SeasonRecord] = {}
    episodes: dict[str, EpisodeRecord] = {}
    series_states: list[UserSeriesStateRecord] = []
    episode_states: list[UserEpisodeStateRecord] = []
    coverage: list[CoverageRecord] = []
    warnings: list[str] = []

    for library in selected:
        lib_id = library.item_id
        accessible = [u for u in users if u.can_access(lib_id)]
        coverage.extend(
            CoverageRecord(user_id=u.id, library_id=lib_id, status=CoverageStatus.NO_ACCESS)
            for u in users
            if not u.can_access(lib_id)
        )
        report(f"{library.name}: {len(accessible)} of {len(users)} users have access")
        accessible.sort(key=lambda u: not u.policy.is_administrator)
        have_details = False
        for n, user in enumerate(accessible, 1):
            details = not have_details
            try:
                series_items = _collect(
                    client, user.id, lib_id, "Series", SERIES_FIELDS if details else None
                )
                episode_items = _collect(
                    client, user.id, lib_id, "Episode", EPISODE_FIELDS if details else None
                )
                season_items = _collect(client, user.id, lib_id, "Season", None) if details else []
            except (JellyfinError, _CountMismatch) as e:
                coverage.append(
                    CoverageRecord(
                        user_id=user.id,
                        library_id=lib_id,
                        status=CoverageStatus.FAILED,
                        error=str(e),
                    )
                )
                report(f"  {n}/{len(accessible)} {user.name}: FAILED - {e}")
                continue

            if details:
                for item in series_items:
                    _note_series(series, item, lib_id)
                for item in season_items:
                    seasons.setdefault(item.id, _season_record(item))
                for item in episode_items:
                    episodes.setdefault(item.id, _episode_record(item))
                have_details = True
            else:
                # Titles this user can see that the details user could not: fetch them.
                unknown_series = [i.id for i in series_items if i.id not in series]
                unknown_episodes = [i.id for i in episode_items if i.id not in episodes]
                if unknown_series:
                    for item in client.items_by_id(
                        user.id, lib_id, unknown_series, "Series", SERIES_FIELDS
                    ):
                        _note_series(series, item, lib_id)
                if unknown_episodes:
                    for item in client.items_by_id(
                        user.id, lib_id, unknown_episodes, "Episode", EPISODE_FIELDS
                    ):
                        episodes.setdefault(item.id, _episode_record(item))
                for item in series_items:
                    if item.id in series:
                        _note_series(series, item, lib_id)

            for item in series_items:
                if item.id in series and item.user_data is not None:
                    series_states.append(
                        UserSeriesStateRecord(
                            series_jellyfin_id=item.id,
                            user_id=user.id,
                            is_favorite=item.user_data.is_favorite,
                            played_percentage=item.user_data.played_percentage,
                            unplayed_item_count=item.user_data.unplayed_item_count,
                        )
                    )
            for item in episode_items:
                if item.id not in episodes:
                    warnings.append(f"No details returned for episode {item.id}; state skipped")
                    continue
                d = item.user_data
                if d is None:
                    continue
                episode_states.append(
                    UserEpisodeStateRecord(
                        episode_jellyfin_id=item.id,
                        user_id=user.id,
                        played=d.played,
                        play_count=d.play_count,
                        resume_ticks=d.playback_position_ticks,
                        last_played_at=parse_jellyfin_time(d.last_played_date),
                        last_played_raw=d.last_played_date,
                    )
                )
            coverage.append(
                CoverageRecord(
                    user_id=user.id,
                    library_id=lib_id,
                    status=CoverageStatus.OK,
                    item_count=len(episode_items),
                    reported_total=len(episode_items),
                )
            )
            what = "episodes with details" if details else "episode states"
            report(
                f"  {n}/{len(accessible)} {user.name}: {len(series_items)} series, "
                f"{len(episode_items)} {what}"
            )

    return ShowsSnapshot(
        fetched_at=fetched_at,
        libraries=[LibraryRecord(jellyfin_id=f.item_id, name=f.name) for f in selected],
        series=list(series.values()),
        seasons=list(seasons.values()),
        episodes=list(episodes.values()),
        series_states=series_states,
        episode_states=episode_states,
        coverage=coverage,
        warnings=warnings,
    )


def _note_series(series: dict[str, SeriesRecord], item: MovieItem, lib_id: str) -> None:
    known = series.get(item.id)
    if known is None:
        series[item.id] = SeriesRecord(
            jellyfin_id=item.id,
            library_ids=[lib_id],
            title=item.name,
            year=item.production_year,
            provider_ids=item.provider_ids,
            path=item.path,
            date_created=parse_jellyfin_time(item.date_created),
            date_created_raw=item.date_created,
        )
    elif lib_id not in known.library_ids:
        known.library_ids.append(lib_id)


def _season_record(item: MovieItem) -> SeasonRecord:
    return SeasonRecord(
        jellyfin_id=item.id,
        series_jellyfin_id=item.series_id or "",
        season_number=item.index_number,
        name=item.name,
    )


def _episode_record(item: MovieItem) -> EpisodeRecord:
    return EpisodeRecord(
        jellyfin_id=item.id,
        series_jellyfin_id=item.series_id or "",
        season_jellyfin_id=item.season_id,
        season_number=item.parent_index_number,
        episode_number=item.index_number,
        name=item.name,
        premiere_date=parse_jellyfin_time(item.premiere_date),
        date_created=parse_jellyfin_time(item.date_created),
    )
