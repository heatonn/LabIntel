"""Fetch every movie from each configured Radarr instance into plain records.

A failed instance is recorded in `instances` and the others still complete, mirroring
how the Jellyfin scan treats a failed user: a gap, not an abort.
"""

from collections.abc import Callable
from datetime import UTC, datetime

from pydantic import BaseModel, Field

from jft.radarr.client import RadarrClient, RadarrError
from jft.radarr.models import Movie
from jft.timeutil import parse_jellyfin_time


class RadarrMovieRecord(BaseModel):
    instance: str  # "hd" or "4k"
    radarr_id: int
    title: str
    year: int | None
    tmdb_id: int | None
    imdb_id: str | None
    added_at: datetime | None  # when Radarr started tracking the movie
    added_raw: str | None
    monitored: bool
    has_file: bool
    size_on_disk: int | None
    file_path: str | None
    file_size: int | None
    file_added_at: datetime | None  # when the current file was imported: the real "added"
    file_added_raw: str | None
    quality_name: str | None
    resolution: int | None
    tags: list[str] = Field(default_factory=list)  # labels, e.g. ["keep"]
    popularity: float | None = None
    tmdb_votes: int | None = None
    tmdb_rating: float | None = None
    imdb_votes: int | None = None
    imdb_rating: float | None = None


class RadarrInstanceRecord(BaseModel):
    name: str
    status: str  # "ok" or "failed"
    version: str | None = None
    movie_count: int = 0
    error: str | None = None


class RadarrSnapshot(BaseModel):
    fetched_at: datetime
    instances: list[RadarrInstanceRecord]
    movies: list[RadarrMovieRecord]
    warnings: list[str] = Field(default_factory=list)

    @property
    def complete(self) -> bool:
        return all(i.status == "ok" for i in self.instances)


def _record(instance: str, m: Movie, tag_names: dict[int, str]) -> RadarrMovieRecord:
    f = m.movie_file
    return RadarrMovieRecord(
        tags=sorted(tag_names[t] for t in m.tags if t in tag_names),
        popularity=m.popularity,
        tmdb_votes=m.ratings.tmdb.votes,
        tmdb_rating=m.ratings.tmdb.value,
        imdb_votes=m.ratings.imdb.votes,
        imdb_rating=m.ratings.imdb.value,
        instance=instance,
        radarr_id=m.id,
        title=m.title,
        year=m.year,
        tmdb_id=m.tmdb_id,
        imdb_id=m.imdb_id or None,
        added_at=parse_jellyfin_time(m.added),
        added_raw=m.added,
        monitored=m.monitored,
        has_file=m.has_file,
        size_on_disk=m.size_on_disk,
        file_path=f.path if f else None,
        file_size=f.size if f else None,
        file_added_at=parse_jellyfin_time(f.date_added) if f else None,
        file_added_raw=f.date_added if f else None,
        quality_name=f.quality.quality.name if f else None,
        resolution=f.quality.quality.resolution if f else None,
    )


def fetch_radarr(
    clients: list[RadarrClient], progress: Callable[[str], None] | None = None
) -> RadarrSnapshot:
    def report(line: str) -> None:
        if progress is not None:
            progress(line)

    fetched_at = datetime.now(UTC)
    instances: list[RadarrInstanceRecord] = []
    movies: list[RadarrMovieRecord] = []
    for client in clients:
        try:
            status = client.system_status()
            tag_names = client.tags()
            items = client.movies()
        except RadarrError as e:
            instances.append(RadarrInstanceRecord(name=client.name, status="failed", error=str(e)))
            report(f"Radarr {client.name}: FAILED - {e}")
            continue
        seen: set[int] = set()
        for m in items:
            if m.id in seen:
                continue
            seen.add(m.id)
            movies.append(_record(client.name, m, tag_names))
        instances.append(
            RadarrInstanceRecord(
                name=client.name, status="ok", version=status.version, movie_count=len(seen)
            )
        )
        with_file = sum(1 for m in items if m.has_file)
        report(
            f"Radarr {client.name}: {len(seen)} movies, {with_file} with a file (v{status.version})"
        )
    return RadarrSnapshot(fetched_at=fetched_at, instances=instances, movies=movies)
