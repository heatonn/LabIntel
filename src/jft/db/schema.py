"""SQLite tables for the toolkit's own data.

Nothing here mirrors Jellyfin's database. The toolkit stores what the scan observed
(`jft.scan` records) plus its own bookkeeping: scan runs and manual exclusions.

Rules the schema enforces:
- Every Jellyfin object is keyed by its Jellyfin ID with a UNIQUE constraint, so a rescan
  updates rows instead of duplicating them.
- One movie can belong to several libraries (movie_libraries is a link table).
- Timestamps are stored as UTC and come back as aware UTC datetimes (UTCDateTime).
- Rows are never deleted by a scan; movies that disappear get `missing_since` instead.
"""

from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import TypeDecorator


class UTCDateTime(TypeDecorator):
    """SQLite has no timezone storage; normalise to UTC on the way in, re-attach it on the way out.

    Without this, a datetime written as aware comes back naive and comparing it with an
    aware cutoff raises TypeError.
    """

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("naive datetime written to a UTCDateTime column")
        return value.astimezone(UTC).replace(tzinfo=None)

    def process_result_value(self, value: datetime | None, dialect) -> datetime | None:
        return None if value is None else value.replace(tzinfo=UTC)


class ScanStatus(StrEnum):
    RUNNING = "running"
    COMPLETE = "complete"  # every user x library request succeeded
    PARTIAL = "partial"  # at least one request failed; old data for those users was kept
    FAILED = "failed"  # nothing usable came back
    INTERRUPTED = "interrupted"  # the process died; set on the next startup


class ExclusionKind(StrEnum):
    KEEP = "keep"
    SNOOZE = "snooze"


class Base(DeclarativeBase):
    pass


class Server(Base):
    __tablename__ = "servers"

    id: Mapped[int] = mapped_column(primary_key=True)
    jellyfin_id: Mapped[str] = mapped_column(String, unique=True)
    name: Mapped[str] = mapped_column(String)
    version: Mapped[str] = mapped_column(String)
    last_seen_scan_id: Mapped[int | None] = mapped_column(ForeignKey("scan_runs.id"))


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    jellyfin_id: Mapped[str] = mapped_column(String, unique=True)
    name: Mapped[str] = mapped_column(String)
    is_administrator: Mapped[bool] = mapped_column(Boolean)
    is_disabled: Mapped[bool] = mapped_column(Boolean)
    first_seen_at: Mapped[datetime] = mapped_column(UTCDateTime)
    last_seen_scan_id: Mapped[int | None] = mapped_column(ForeignKey("scan_runs.id"))
    missing_since: Mapped[datetime | None] = mapped_column(UTCDateTime)


class Library(Base):
    __tablename__ = "libraries"

    id: Mapped[int] = mapped_column(primary_key=True)
    jellyfin_id: Mapped[str] = mapped_column(String, unique=True)
    name: Mapped[str] = mapped_column(String)
    last_seen_scan_id: Mapped[int | None] = mapped_column(ForeignKey("scan_runs.id"))


class Movie(Base):
    __tablename__ = "movies"

    id: Mapped[int] = mapped_column(primary_key=True)
    jellyfin_item_id: Mapped[str] = mapped_column(String, unique=True)
    title: Mapped[str] = mapped_column(String)
    year: Mapped[int | None] = mapped_column(Integer)
    provider_ids: Mapped[dict] = mapped_column(JSON, default=dict)
    location_type: Mapped[str | None] = mapped_column(String)
    date_created: Mapped[datetime | None] = mapped_column(UTCDateTime, index=True)
    date_created_raw: Mapped[str | None] = mapped_column(String)
    first_seen_at: Mapped[datetime] = mapped_column(UTCDateTime)
    last_seen_scan_id: Mapped[int | None] = mapped_column(ForeignKey("scan_runs.id"))
    missing_since: Mapped[datetime | None] = mapped_column(UTCDateTime, index=True)

    media_sources: Mapped[list["MediaSource"]] = relationship(
        back_populates="movie", cascade="all, delete-orphan"
    )
    libraries: Mapped[list[Library]] = relationship(secondary="movie_libraries", viewonly=True)


class MovieLibrary(Base):
    """Link table: a movie can be in more than one library."""

    __tablename__ = "movie_libraries"

    movie_id: Mapped[int] = mapped_column(ForeignKey("movies.id"), primary_key=True)
    library_id: Mapped[int] = mapped_column(ForeignKey("libraries.id"), primary_key=True)


class MediaSource(Base):
    __tablename__ = "media_sources"
    __table_args__ = (UniqueConstraint("movie_id", "jellyfin_source_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    movie_id: Mapped[int] = mapped_column(ForeignKey("movies.id"), index=True)
    jellyfin_source_id: Mapped[str] = mapped_column(String)
    path: Mapped[str | None] = mapped_column(String)
    size_bytes: Mapped[int | None] = mapped_column(Integer, index=True)
    container: Mapped[str | None] = mapped_column(String)
    video_codec: Mapped[str | None] = mapped_column(String)
    width: Mapped[int | None] = mapped_column(Integer)
    height: Mapped[int | None] = mapped_column(Integer)

    movie: Mapped[Movie] = relationship(back_populates="media_sources")


class UserItemState(Base):
    """One user's watch state for one movie, as last observed."""

    __tablename__ = "user_item_states"
    __table_args__ = (UniqueConstraint("movie_id", "user_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    movie_id: Mapped[int] = mapped_column(ForeignKey("movies.id"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    played: Mapped[bool] = mapped_column(Boolean)
    play_count: Mapped[int] = mapped_column(Integer)
    is_favorite: Mapped[bool] = mapped_column(Boolean)
    resume_ticks: Mapped[int] = mapped_column(Integer)
    last_played_at: Mapped[datetime | None] = mapped_column(UTCDateTime, index=True)
    last_played_raw: Mapped[str | None] = mapped_column(String)
    observed_at: Mapped[datetime] = mapped_column(UTCDateTime)
    scan_id: Mapped[int] = mapped_column(ForeignKey("scan_runs.id"))


class ScanRun(Base):
    __tablename__ = "scan_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    status: Mapped[str] = mapped_column(String, index=True)
    fetched_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    jellyfin_version: Mapped[str | None] = mapped_column(String)
    toolkit_version: Mapped[str] = mapped_column(String)
    coverage: Mapped[list] = mapped_column(JSON, default=list)
    warnings: Mapped[list] = mapped_column(JSON, default=list)
    movie_count: Mapped[int] = mapped_column(Integer, default=0)
    state_count: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(String)


class RadarrMovie(Base):
    """One Radarr instance's record of a movie, linked to the Jellyfin movie when matched.

    `file_added_at` is the trustworthy "when was this added" date; Jellyfin's DateCreated
    uses file modification times and is wrong for some titles (docs/setup-notes.md).
    """

    __tablename__ = "radarr_movies"
    __table_args__ = (UniqueConstraint("instance", "radarr_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    instance: Mapped[str] = mapped_column(String)  # "hd" or "4k"
    radarr_id: Mapped[int] = mapped_column(Integer)
    movie_id: Mapped[int | None] = mapped_column(ForeignKey("movies.id"), index=True)
    matched_by: Mapped[str | None] = mapped_column(String)  # "tmdb", "imdb" or None
    title: Mapped[str] = mapped_column(String)
    year: Mapped[int | None] = mapped_column(Integer)
    tmdb_id: Mapped[int | None] = mapped_column(Integer, index=True)
    imdb_id: Mapped[str | None] = mapped_column(String, index=True)
    added_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    added_raw: Mapped[str | None] = mapped_column(String)
    monitored: Mapped[bool] = mapped_column(Boolean)
    has_file: Mapped[bool] = mapped_column(Boolean)
    size_on_disk: Mapped[int | None] = mapped_column(Integer)
    file_path: Mapped[str | None] = mapped_column(String)
    file_size: Mapped[int | None] = mapped_column(Integer)
    file_added_at: Mapped[datetime | None] = mapped_column(UTCDateTime, index=True)
    file_added_raw: Mapped[str | None] = mapped_column(String)
    quality_name: Mapped[str | None] = mapped_column(String)
    resolution: Mapped[int | None] = mapped_column(Integer)
    # Added in revision 0002 (Milestone 4): tag labels and popularity signals.
    tags: Mapped[list | None] = mapped_column(JSON)
    popularity: Mapped[float | None] = mapped_column(Float)
    tmdb_votes: Mapped[int | None] = mapped_column(Integer)
    tmdb_rating: Mapped[float | None] = mapped_column(Float)
    imdb_votes: Mapped[int | None] = mapped_column(Integer)
    imdb_rating: Mapped[float | None] = mapped_column(Float)
    first_seen_at: Mapped[datetime] = mapped_column(UTCDateTime)
    last_seen_scan_id: Mapped[int | None] = mapped_column(ForeignKey("scan_runs.id"))
    missing_since: Mapped[datetime | None] = mapped_column(UTCDateTime)

    movie: Mapped[Movie | None] = relationship(viewonly=True)


class RadarrRun(Base):
    """Per scan, per instance: did the Radarr fetch succeed? Kept apart from scan_runs so
    adding Radarr needed no change to an existing table (no migrations yet)."""

    __tablename__ = "radarr_runs"
    __table_args__ = (UniqueConstraint("scan_id", "instance"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    scan_id: Mapped[int] = mapped_column(ForeignKey("scan_runs.id"), index=True)
    instance: Mapped[str] = mapped_column(String)
    status: Mapped[str] = mapped_column(String)
    version: Mapped[str | None] = mapped_column(String)
    movie_count: Mapped[int] = mapped_column(Integer, default=0)
    matched_count: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(String)
    fetched_at: Mapped[datetime] = mapped_column(UTCDateTime)


class Series(Base):
    """A Jellyfin series (revision 0005). Seasons and episodes hang off it."""

    __tablename__ = "series"

    id: Mapped[int] = mapped_column(primary_key=True)
    jellyfin_id: Mapped[str] = mapped_column(String, unique=True)
    title: Mapped[str] = mapped_column(String)
    year: Mapped[int | None] = mapped_column(Integer)
    provider_ids: Mapped[dict] = mapped_column(JSON, default=dict)
    path: Mapped[str | None] = mapped_column(String)
    date_created: Mapped[datetime | None] = mapped_column(UTCDateTime)
    date_created_raw: Mapped[str | None] = mapped_column(String)
    first_seen_at: Mapped[datetime] = mapped_column(UTCDateTime)
    last_seen_scan_id: Mapped[int | None] = mapped_column(ForeignKey("scan_runs.id"))
    missing_since: Mapped[datetime | None] = mapped_column(UTCDateTime, index=True)

    seasons: Mapped[list["Season"]] = relationship(back_populates="series")


class SeriesLibrary(Base):
    __tablename__ = "series_libraries"

    series_id: Mapped[int] = mapped_column(ForeignKey("series.id"), primary_key=True)
    library_id: Mapped[int] = mapped_column(ForeignKey("libraries.id"), primary_key=True)


class Season(Base):
    __tablename__ = "seasons"

    id: Mapped[int] = mapped_column(primary_key=True)
    jellyfin_id: Mapped[str] = mapped_column(String, unique=True)
    series_id: Mapped[int] = mapped_column(ForeignKey("series.id"), index=True)
    season_number: Mapped[int | None] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String)
    last_seen_scan_id: Mapped[int | None] = mapped_column(ForeignKey("scan_runs.id"))
    missing_since: Mapped[datetime | None] = mapped_column(UTCDateTime)

    series: Mapped[Series] = relationship(back_populates="seasons")


class Episode(Base):
    __tablename__ = "episodes"

    id: Mapped[int] = mapped_column(primary_key=True)
    jellyfin_id: Mapped[str] = mapped_column(String, unique=True)
    series_id: Mapped[int] = mapped_column(ForeignKey("series.id"), index=True)
    season_id: Mapped[int | None] = mapped_column(ForeignKey("seasons.id"), index=True)
    season_number: Mapped[int | None] = mapped_column(Integer, index=True)
    episode_number: Mapped[int | None] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String)
    premiere_date: Mapped[datetime | None] = mapped_column(UTCDateTime)
    date_created: Mapped[datetime | None] = mapped_column(UTCDateTime)
    first_seen_at: Mapped[datetime] = mapped_column(UTCDateTime)
    last_seen_scan_id: Mapped[int | None] = mapped_column(ForeignKey("scan_runs.id"))
    missing_since: Mapped[datetime | None] = mapped_column(UTCDateTime)


class UserSeriesState(Base):
    """A user's aggregate state for a series: favorite, played percentage."""

    __tablename__ = "user_series_states"
    __table_args__ = (UniqueConstraint("series_id", "user_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    series_id: Mapped[int] = mapped_column(ForeignKey("series.id"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    is_favorite: Mapped[bool] = mapped_column(Boolean)
    played_percentage: Mapped[float | None] = mapped_column(Float)
    unplayed_item_count: Mapped[int | None] = mapped_column(Integer)
    observed_at: Mapped[datetime] = mapped_column(UTCDateTime)
    scan_id: Mapped[int] = mapped_column(ForeignKey("scan_runs.id"))


class UserEpisodeState(Base):
    """A user's watch state for one episode. Hundreds of thousands of rows; written in bulk."""

    __tablename__ = "user_episode_states"
    __table_args__ = (UniqueConstraint("episode_id", "user_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    episode_id: Mapped[int] = mapped_column(ForeignKey("episodes.id"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    played: Mapped[bool] = mapped_column(Boolean)
    play_count: Mapped[int] = mapped_column(Integer)
    resume_ticks: Mapped[int] = mapped_column(Integer)
    last_played_at: Mapped[datetime | None] = mapped_column(UTCDateTime, index=True)
    last_played_raw: Mapped[str | None] = mapped_column(String)
    observed_at: Mapped[datetime] = mapped_column(UTCDateTime)
    scan_id: Mapped[int] = mapped_column(ForeignKey("scan_runs.id"))


class ShowsRun(Base):
    """Per scan: the TV-library coverage, kept apart from the movie coverage in scan_runs."""

    __tablename__ = "shows_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    scan_id: Mapped[int] = mapped_column(ForeignKey("scan_runs.id"), unique=True)
    status: Mapped[str] = mapped_column(String)
    fetched_at: Mapped[datetime] = mapped_column(UTCDateTime)
    coverage: Mapped[list] = mapped_column(JSON, default=list)
    warnings: Mapped[list] = mapped_column(JSON, default=list)
    series_count: Mapped[int] = mapped_column(Integer, default=0)
    episode_count: Mapped[int] = mapped_column(Integer, default=0)
    state_count: Mapped[int] = mapped_column(Integer, default=0)


class SonarrSeries(Base):
    """One Sonarr series (revision 0004). Linked to a Jellyfin series from revision 0005."""

    __tablename__ = "sonarr_series"

    id: Mapped[int] = mapped_column(primary_key=True)
    sonarr_id: Mapped[int] = mapped_column(Integer, unique=True)
    series_id: Mapped[int | None] = mapped_column(ForeignKey("series.id"), index=True)
    matched_by: Mapped[str | None] = mapped_column(String)  # tvdb / imdb / folder
    title: Mapped[str] = mapped_column(String)
    year: Mapped[int | None] = mapped_column(Integer)
    tvdb_id: Mapped[int | None] = mapped_column(Integer, index=True)
    imdb_id: Mapped[str | None] = mapped_column(String, index=True)
    path: Mapped[str | None] = mapped_column(String)
    series_type: Mapped[str | None] = mapped_column(String)
    status: Mapped[str | None] = mapped_column(String)
    ended: Mapped[bool] = mapped_column(Boolean)
    monitored: Mapped[bool] = mapped_column(Boolean)
    added_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    added_raw: Mapped[str | None] = mapped_column(String)
    tags: Mapped[list | None] = mapped_column(JSON)
    votes: Mapped[int | None] = mapped_column(Integer)
    rating: Mapped[float | None] = mapped_column(Float)
    last_season_number: Mapped[int | None] = mapped_column(Integer)
    first_seen_at: Mapped[datetime] = mapped_column(UTCDateTime)
    last_seen_scan_id: Mapped[int | None] = mapped_column(ForeignKey("scan_runs.id"))
    missing_since: Mapped[datetime | None] = mapped_column(UTCDateTime)

    seasons: Mapped[list["SonarrSeason"]] = relationship(
        back_populates="series", cascade="all, delete-orphan"
    )


class SonarrSeason(Base):
    """One season of a Sonarr series: file counts, sizes, air dates, import dates."""

    __tablename__ = "sonarr_seasons"
    __table_args__ = (UniqueConstraint("sonarr_series_id", "season_number"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    sonarr_series_id: Mapped[int] = mapped_column(ForeignKey("sonarr_series.id"), index=True)
    season_number: Mapped[int] = mapped_column(Integer)
    monitored: Mapped[bool] = mapped_column(Boolean)
    episode_count: Mapped[int] = mapped_column(Integer)
    total_episode_count: Mapped[int] = mapped_column(Integer)
    episode_file_count: Mapped[int] = mapped_column(Integer)
    size_on_disk: Mapped[int] = mapped_column(Integer)
    previous_airing: Mapped[datetime | None] = mapped_column(UTCDateTime)
    next_airing: Mapped[datetime | None] = mapped_column(UTCDateTime)
    earliest_file_added_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    latest_file_added_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    files_observed: Mapped[bool] = mapped_column(Boolean)
    last_seen_scan_id: Mapped[int | None] = mapped_column(ForeignKey("scan_runs.id"))
    missing_since: Mapped[datetime | None] = mapped_column(UTCDateTime)

    series: Mapped[SonarrSeries] = relationship(back_populates="seasons")


class SonarrRun(Base):
    __tablename__ = "sonarr_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    scan_id: Mapped[int] = mapped_column(ForeignKey("scan_runs.id"), unique=True)
    status: Mapped[str] = mapped_column(String)
    version: Mapped[str | None] = mapped_column(String)
    series_count: Mapped[int] = mapped_column(Integer, default=0)
    season_count: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(String)
    fetched_at: Mapped[datetime] = mapped_column(UTCDateTime)


class RadarrTagAction(Base):
    """Journal of every tag the toolkit added or removed in Radarr (revision 0003).

    The toolkit's only writes. Never deleted; `ok`/`error` record whether the call landed.
    """

    __tablename__ = "radarr_tag_actions"

    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, index=True)
    scan_id: Mapped[int | None] = mapped_column(ForeignKey("scan_runs.id"))
    instance: Mapped[str] = mapped_column(String)
    radarr_id: Mapped[int] = mapped_column(Integer, index=True)
    movie_id: Mapped[int | None] = mapped_column(ForeignKey("movies.id"), index=True)
    title: Mapped[str] = mapped_column(String)
    tag: Mapped[str] = mapped_column(String)
    action: Mapped[str] = mapped_column(String)  # add / remove
    category: Mapped[str | None] = mapped_column(String)  # the finding at the time
    explanation: Mapped[str | None] = mapped_column(String)
    toolkit_version: Mapped[str] = mapped_column(String)
    ok: Mapped[bool] = mapped_column(Boolean)
    error: Mapped[str | None] = mapped_column(String)


class SonarrSeasonAction(Base):
    """Journal of every change the toolkit made in Sonarr, per season (revision 0006).

    `action` is unmonitor / monitor (re-monitor) / tag_add / tag_remove, or `preexisting`:
    a season that was already unmonitored for deletion before the toolkit first ran, recorded
    so the journal can tell the owner's marks from the toolkit's. Never deleted.
    """

    __tablename__ = "sonarr_season_actions"

    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, index=True)
    scan_id: Mapped[int | None] = mapped_column(ForeignKey("scan_runs.id"))
    sonarr_id: Mapped[int] = mapped_column(Integer, index=True)
    series_id: Mapped[int | None] = mapped_column(ForeignKey("series.id"), index=True)
    title: Mapped[str] = mapped_column(String)
    season_number: Mapped[int | None] = mapped_column(Integer)  # None for series tag actions
    action: Mapped[str] = mapped_column(String)
    tag: Mapped[str | None] = mapped_column(String)
    category: Mapped[str | None] = mapped_column(String)
    explanation: Mapped[str | None] = mapped_column(String)
    toolkit_version: Mapped[str] = mapped_column(String)
    ok: Mapped[bool] = mapped_column(Boolean)
    error: Mapped[str | None] = mapped_column(String)


class JellyfinCollectionAction(Base):
    """Journal of every change the toolkit made to the Leaving Soon collection in Jellyfin
    (revision 0007, decision 0017). Collection membership only; never a file, never a
    library item. `action` is create / add / remove."""

    __tablename__ = "jellyfin_collection_actions"

    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, index=True)
    scan_id: Mapped[int | None] = mapped_column(ForeignKey("scan_runs.id"))
    collection_id: Mapped[str] = mapped_column(String, index=True)
    collection_name: Mapped[str] = mapped_column(String)
    item_id: Mapped[str | None] = mapped_column(String, index=True)  # None for create
    title: Mapped[str] = mapped_column(String)
    kind: Mapped[str] = mapped_column(String)  # movie / season / collection
    action: Mapped[str] = mapped_column(String)
    toolkit_version: Mapped[str] = mapped_column(String)
    ok: Mapped[bool] = mapped_column(Boolean)
    error: Mapped[str | None] = mapped_column(String)


class WatchlistItem(Base):
    """One item on one user's watchlist, as of the last scan that read that user's list
    (revision 0008, decision 0019). Current state, not history: a user's rows are replaced
    whenever their list is fetched again."""

    __tablename__ = "watchlist_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    jellyfin_item_id: Mapped[str] = mapped_column(String, index=True)
    item_type: Mapped[str | None] = mapped_column(String)  # Movie / Series / Season / Episode
    title: Mapped[str] = mapped_column(String)
    observed_at: Mapped[datetime] = mapped_column(UTCDateTime)
    scan_id: Mapped[int] = mapped_column(ForeignKey("scan_runs.id"))


class SeasonExclusion(Base):
    """A manual keep rule or snooze on one season (revision 0006). Toolkit state only."""

    __tablename__ = "season_exclusions"

    id: Mapped[int] = mapped_column(primary_key=True)
    season_id: Mapped[int] = mapped_column(ForeignKey("seasons.id"), index=True)
    kind: Mapped[str] = mapped_column(String)
    reason: Mapped[str | None] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime)
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    removed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class Exclusion(Base):
    """A manual keep rule or snooze. Toolkit state only; Jellyfin never sees these."""

    __tablename__ = "exclusions"

    id: Mapped[int] = mapped_column(primary_key=True)
    movie_id: Mapped[int] = mapped_column(ForeignKey("movies.id"), index=True)
    kind: Mapped[str] = mapped_column(String)
    reason: Mapped[str | None] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime)
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    removed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
