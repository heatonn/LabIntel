"""Fetch every series from Sonarr and reduce its files to one record per season.

One `GET /series` plus one `GET /episodefile?seriesId=` per series that has files. A failed
per-series call marks that series' seasons as unobserved rather than aborting the fetch.
"""

from collections.abc import Callable
from datetime import UTC, datetime

from pydantic import BaseModel, Field

from jft.sonarr.client import SonarrClient, SonarrError
from jft.sonarr.models import EpisodeFile, Series
from jft.timeutil import parse_jellyfin_time


class SonarrSeriesRecord(BaseModel):
    sonarr_id: int
    title: str
    year: int | None
    tvdb_id: int | None
    imdb_id: str | None
    path: str | None
    series_type: str | None
    status: str | None
    ended: bool
    monitored: bool
    added_at: datetime | None
    added_raw: str | None
    tags: list[str] = Field(default_factory=list)
    votes: int | None = None
    rating: float | None = None
    last_season_number: int | None = None  # highest non-special season Sonarr knows


class SonarrSeasonRecord(BaseModel):
    sonarr_series_id: int
    season_number: int
    monitored: bool
    episode_count: int  # aired
    total_episode_count: int  # including unaired
    episode_file_count: int
    size_on_disk: int
    previous_airing: datetime | None
    next_airing: datetime | None
    earliest_file_added_at: datetime | None  # when the first file of the season was imported
    latest_file_added_at: datetime | None
    files_observed: bool  # False when the episodefile call for the series failed


class SonarrSnapshot(BaseModel):
    fetched_at: datetime
    status: str  # ok / failed
    version: str | None = None
    series: list[SonarrSeriesRecord] = Field(default_factory=list)
    seasons: list[SonarrSeasonRecord] = Field(default_factory=list)
    error: str | None = None
    warnings: list[str] = Field(default_factory=list)

    @property
    def complete(self) -> bool:
        return self.status == "ok" and all(s.files_observed for s in self.seasons)


def _series_record(s: Series, tag_names: dict[int, str]) -> SonarrSeriesRecord:
    numbered = [x.season_number for x in s.seasons if x.season_number > 0]
    return SonarrSeriesRecord(
        sonarr_id=s.id,
        title=s.title,
        year=s.year,
        tvdb_id=s.tvdb_id,
        imdb_id=s.imdb_id or None,
        path=s.path,
        series_type=s.series_type,
        status=s.status,
        ended=s.ended,
        monitored=s.monitored,
        added_at=parse_jellyfin_time(s.added),
        added_raw=s.added,
        tags=sorted(tag_names[t] for t in s.tags if t in tag_names),
        votes=s.ratings.votes,
        rating=s.ratings.value,
        last_season_number=max(numbered) if numbered else None,
    )


def _season_records(s: Series, files: list[EpisodeFile] | None) -> list[SonarrSeasonRecord]:
    by_season: dict[int, list[EpisodeFile]] = {}
    for f in files or []:
        by_season.setdefault(f.season_number, []).append(f)
    out = []
    for season in s.seasons:
        st = season.statistics
        added = [parse_jellyfin_time(f.date_added) for f in by_season.get(season.season_number, [])]
        added = [a for a in added if a]
        out.append(
            SonarrSeasonRecord(
                sonarr_series_id=s.id,
                season_number=season.season_number,
                monitored=season.monitored,
                episode_count=st.episode_count,
                total_episode_count=st.total_episode_count,
                episode_file_count=st.episode_file_count,
                size_on_disk=st.size_on_disk,
                previous_airing=parse_jellyfin_time(st.previous_airing),
                next_airing=parse_jellyfin_time(st.next_airing),
                earliest_file_added_at=min(added) if added else None,
                latest_file_added_at=max(added) if added else None,
                files_observed=files is not None,
            )
        )
    return out


def fetch_sonarr(
    client: SonarrClient, progress: Callable[[str], None] | None = None
) -> SonarrSnapshot:
    def report(line: str) -> None:
        if progress is not None:
            progress(line)

    fetched_at = datetime.now(UTC)
    try:
        status = client.system_status()
        tag_names = client.tags()
        all_series = client.series()
    except SonarrError as e:
        report(f"Sonarr: FAILED - {e}")
        return SonarrSnapshot(fetched_at=fetched_at, status="failed", error=str(e))

    series_out: list[SonarrSeriesRecord] = []
    seasons_out: list[SonarrSeasonRecord] = []
    warnings: list[str] = []
    seen: set[int] = set()
    failed_files = 0
    for s in all_series:
        if s.id in seen:
            continue
        seen.add(s.id)
        series_out.append(_series_record(s, tag_names))
        files: list[EpisodeFile] | None
        has_files = any(x.statistics.episode_file_count for x in s.seasons)
        if not has_files:
            files = []
        else:
            try:
                files = client.episode_files(s.id)
            except SonarrError as e:
                files = None
                failed_files += 1
                warnings.append(f"Sonarr: episode files for {s.title!r} failed: {e}")
        seasons_out.extend(_season_records(s, files))
    with_files = sum(1 for x in seasons_out if x.episode_file_count)
    report(
        f"Sonarr: {len(series_out)} series, {len(seasons_out)} seasons, {with_files} with files"
        f" (v{status.version})" + (f"; {failed_files} series' files failed" if failed_files else "")
    )
    return SonarrSnapshot(
        fetched_at=fetched_at,
        status="ok",
        version=status.version,
        series=series_out,
        seasons=seasons_out,
        warnings=warnings,
    )
