"""Save scan snapshots to SQLite and keep prior evidence when a scan is incomplete.

Rules (see docs/decisions/0002-persistence.md):
- Upsert by Jellyfin ID: saving the same snapshot twice changes nothing but scan_runs.
- A user whose request failed keeps their previous state rows untouched.
- A library counts as *observed* only if at least one user's request for it succeeded.
  Only observed libraries can mark a movie missing or change its library links.
- Nothing is deleted by a scan. Movies and users that disappear get `missing_since`.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import create_engine, delete, func, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session, selectinload, sessionmaker

from jft import __version__
from jft.db.migrate import upgrade
from jft.db.schema import (
    Base,
    Episode,
    Exclusion,
    ExclusionKind,
    JellyfinCollectionAction,
    Library,
    MediaSource,
    Movie,
    MovieLibrary,
    RadarrMovie,
    RadarrRun,
    RadarrTagAction,
    ScanRun,
    ScanStatus,
    Season,
    SeasonExclusion,
    Series,
    SeriesLibrary,
    Server,
    ShowsRun,
    SonarrRun,
    SonarrSeason,
    SonarrSeasonAction,
    SonarrSeries,
    User,
    UserEpisodeState,
    UserItemState,
    UserSeriesState,
    WatchlistItem,
)
from jft.radarr.fetch import RadarrSnapshot
from jft.scan import CoverageStatus, Snapshot
from jft.shows import ShowsSnapshot
from jft.sonarr.fetch import SonarrSnapshot
from jft.watchlist import WatchlistSnapshot


def _basename(path: str) -> str:
    """Case-folded final path component, whatever the separator (Radarr and Jellyfin may
    see the same share through different mounts, so only the file name is comparable)."""
    return path.replace("\\", "/").rsplit("/", 1)[-1].casefold()


EPISODE_STATE_CHUNK = 3000  # rows per bulk upsert; 9 columns x 3000 = 27,000 < 32,766


@dataclass
class SeasonJournalState:
    """The journal reduced to "what did the toolkit do that still stands" (V0.2 M4)."""

    known: set[tuple[int, int]] = field(default_factory=set)  # any row for (sonarr id, season)
    unmonitored_by_toolkit: set[tuple[int, int]] = field(default_factory=set)
    tagged_by_toolkit: set[int] = field(default_factory=set)  # sonarr ids


@dataclass
class ShowsSaveResult:
    series_new: int = 0
    series_updated: int = 0
    series_marked_missing: int = 0
    episodes_new: int = 0
    episode_states_written: int = 0
    matched_sonarr: int = 0


@dataclass
class SonarrSaveResult:
    series_new: int = 0
    series_updated: int = 0
    series_marked_missing: int = 0
    seasons_written: int = 0
    matched: int = 0  # Sonarr series linked to a Jellyfin series


@dataclass
class RadarrSaveResult:
    movies_written: int
    matched: int  # linked to a Jellyfin movie by TMDB or IMDB id
    unmatched: int


@dataclass
class SaveResult:
    scan_id: int
    status: ScanStatus
    movies_new: int
    movies_updated: int
    movies_marked_missing: int
    states_written: int
    users_kept: int  # users whose request failed and whose old states were left alone


class Store:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.engine = create_engine(f"sqlite:///{self.path}")
        # Migrations, not create_all: an existing file is upgraded in place and a database
        # made before migrations existed is stamped as the initial revision first.
        self.applied_migrations = upgrade(self.engine)
        self._session_factory = sessionmaker(self.engine, expire_on_commit=False)

    @contextmanager
    def session(self) -> Iterator[Session]:
        with self._session_factory() as session:
            yield session

    # -- scan run lifecycle ------------------------------------------------------------

    def mark_interrupted(self) -> int:
        """Any scan still `running` when we start up died with the previous process."""
        with self.session() as s:
            stale = s.scalars(select(ScanRun).where(ScanRun.status == ScanStatus.RUNNING)).all()
            for run in stale:
                run.status = ScanStatus.INTERRUPTED
                run.finished_at = datetime.now(UTC)
            s.commit()
            return len(stale)

    def start_scan(self) -> int:
        with self.session() as s:
            run = ScanRun(
                started_at=datetime.now(UTC),
                status=ScanStatus.RUNNING,
                toolkit_version=__version__,
            )
            s.add(run)
            s.commit()
            return run.id

    def fail_scan(self, scan_id: int, error: str) -> None:
        with self.session() as s:
            run = s.get(ScanRun, scan_id)
            run.status = ScanStatus.FAILED
            run.error = error
            run.finished_at = datetime.now(UTC)
            s.commit()

    # -- saving --------------------------------------------------------------------------

    def save_snapshot(self, snapshot: Snapshot, scan_id: int) -> SaveResult:
        """Write one snapshot in a single transaction."""
        with self.session() as s:
            run = s.get(ScanRun, scan_id)
            if run is None:
                raise ValueError(f"scan {scan_id} does not exist; call start_scan first")
            now = snapshot.fetched_at

            self._upsert_server(s, snapshot, scan_id)
            users_by_jid = self._upsert_users(s, snapshot, scan_id, now)
            libs_by_jid = self._upsert_libraries(s, snapshot, scan_id)
            observed = {c.library_id for c in snapshot.coverage if c.status is CoverageStatus.OK}
            new, updated, movies_by_jid = self._upsert_movies(s, snapshot, scan_id, now)
            self._sync_library_links(s, snapshot, movies_by_jid, libs_by_jid, observed)
            missing = self._mark_missing_movies(s, snapshot, libs_by_jid, observed, now)
            states = self._upsert_states(s, snapshot, scan_id, movies_by_jid, users_by_jid, now)

            failed_users = {
                c.user_id for c in snapshot.coverage if c.status is CoverageStatus.FAILED
            }
            run.status = ScanStatus.COMPLETE if snapshot.complete else ScanStatus.PARTIAL
            run.finished_at = datetime.now(UTC)
            run.fetched_at = now
            run.jellyfin_version = snapshot.server.version
            run.coverage = [c.model_dump(mode="json") for c in snapshot.coverage]
            run.warnings = list(snapshot.warnings)
            run.movie_count = len(snapshot.movies)
            run.state_count = states
            s.commit()
            return SaveResult(
                scan_id=scan_id,
                status=ScanStatus(run.status),
                movies_new=new,
                movies_updated=updated,
                movies_marked_missing=missing,
                states_written=states,
                users_kept=len(failed_users),
            )

    @staticmethod
    def _upsert_server(s: Session, snapshot: Snapshot, scan_id: int) -> None:
        rec = snapshot.server
        row = s.scalar(select(Server).where(Server.jellyfin_id == rec.jellyfin_id))
        if row is None:
            row = Server(jellyfin_id=rec.jellyfin_id, name=rec.name, version=rec.version)
            s.add(row)
        row.name, row.version, row.last_seen_scan_id = rec.name, rec.version, scan_id

    @staticmethod
    def _upsert_users(
        s: Session, snapshot: Snapshot, scan_id: int, now: datetime
    ) -> dict[str, User]:
        existing = {u.jellyfin_id: u for u in s.scalars(select(User)).all()}
        seen: set[str] = set()
        for rec in snapshot.users:
            row = existing.get(rec.jellyfin_id)
            if row is None:
                row = User(jellyfin_id=rec.jellyfin_id, name=rec.name, first_seen_at=now)
                s.add(row)
                existing[rec.jellyfin_id] = row
            row.name = rec.name
            row.is_administrator = rec.is_administrator
            row.is_disabled = rec.is_disabled
            row.last_seen_scan_id = scan_id
            row.missing_since = None
            seen.add(rec.jellyfin_id)
        # /Users is fetched whole or the scan aborts, so an absent user really is gone.
        for jid, row in existing.items():
            if jid not in seen and row.missing_since is None:
                row.missing_since = now
        s.flush()
        return existing

    @staticmethod
    def _upsert_libraries(s: Session, snapshot: Snapshot, scan_id: int) -> dict[str, Library]:
        existing = {lib.jellyfin_id: lib for lib in s.scalars(select(Library)).all()}
        for rec in snapshot.libraries:
            row = existing.get(rec.jellyfin_id)
            if row is None:
                row = Library(jellyfin_id=rec.jellyfin_id, name=rec.name)
                s.add(row)
                existing[rec.jellyfin_id] = row
            row.name = rec.name
            row.last_seen_scan_id = scan_id
        s.flush()
        return existing

    @staticmethod
    def _upsert_movies(
        s: Session, snapshot: Snapshot, scan_id: int, now: datetime
    ) -> tuple[int, int, dict[str, Movie]]:
        existing = {m.jellyfin_item_id: m for m in s.scalars(select(Movie)).all()}
        new = updated = 0
        for rec in snapshot.movies:
            row = existing.get(rec.jellyfin_item_id)
            if row is None:
                row = Movie(
                    jellyfin_item_id=rec.jellyfin_item_id, title=rec.title, first_seen_at=now
                )
                s.add(row)
                existing[rec.jellyfin_item_id] = row
                new += 1
            else:
                updated += 1
            row.title = rec.title
            row.year = rec.year
            row.provider_ids = dict(rec.provider_ids)
            row.location_type = rec.location_type
            row.date_created = rec.date_created
            row.date_created_raw = rec.date_created_raw
            row.last_seen_scan_id = scan_id
            row.missing_since = None

            # Media sources are file facts, not evidence: mirror what the server reports.
            by_source = {ms.jellyfin_source_id: ms for ms in row.media_sources}
            wanted: set[str] = set()
            for src in rec.media_sources:
                wanted.add(src.jellyfin_source_id)
                ms = by_source.get(src.jellyfin_source_id)
                if ms is None:
                    ms = MediaSource(jellyfin_source_id=src.jellyfin_source_id)
                    row.media_sources.append(ms)
                ms.path = src.path
                ms.size_bytes = src.size_bytes
                ms.container = src.container
                ms.video_codec = src.video_codec
                ms.width = src.width
                ms.height = src.height
            for ms in list(row.media_sources):
                if ms.jellyfin_source_id not in wanted:
                    row.media_sources.remove(ms)
        s.flush()
        return new, updated, existing

    @staticmethod
    def _sync_library_links(
        s: Session,
        snapshot: Snapshot,
        movies_by_jid: dict[str, Movie],
        libs_by_jid: dict[str, Library],
        observed: set[str],
    ) -> None:
        """Make movie<->library links match the snapshot, for observed libraries only."""
        observed_db_ids = {libs_by_jid[j].id for j in observed if j in libs_by_jid}
        if not observed_db_ids:
            return
        current = {
            (ml.movie_id, ml.library_id)
            for ml in s.scalars(
                select(MovieLibrary).where(MovieLibrary.library_id.in_(observed_db_ids))
            ).all()
        }
        wanted = {
            (movies_by_jid[m.jellyfin_item_id].id, libs_by_jid[lib].id)
            for m in snapshot.movies
            for lib in m.library_ids
            if lib in observed
        }
        for movie_id, library_id in wanted - current:
            s.add(MovieLibrary(movie_id=movie_id, library_id=library_id))
        # Drop a link only when the movie is still on the server but no longer in that
        # library (it moved). A movie absent from the whole snapshot keeps its links so
        # we still know where it last lived; _mark_missing_movies uses them.
        present_db_ids = {movies_by_jid[m.jellyfin_item_id].id for m in snapshot.movies}
        for movie_id, library_id in current - wanted:
            if movie_id not in present_db_ids:
                continue
            link = s.get(MovieLibrary, (movie_id, library_id))
            if link is not None:
                s.delete(link)
        s.flush()

    @staticmethod
    def _mark_missing_movies(
        s: Session,
        snapshot: Snapshot,
        libs_by_jid: dict[str, Library],
        observed: set[str],
        now: datetime,
    ) -> int:
        """A movie is missing only if every library it belonged to was observed without it."""
        if not snapshot.complete or not observed:
            # An incomplete scan cannot distinguish "gone" from "not fetched".
            return 0
        present = {m.jellyfin_item_id for m in snapshot.movies}
        observed_db_ids = {libs_by_jid[j].id for j in observed if j in libs_by_jid}
        marked = 0
        for movie in s.scalars(select(Movie).where(Movie.missing_since.is_(None))).all():
            if movie.jellyfin_item_id in present:
                continue
            link_ids = {
                ml.library_id
                for ml in s.scalars(
                    select(MovieLibrary).where(MovieLibrary.movie_id == movie.id)
                ).all()
            }
            if link_ids and link_ids <= observed_db_ids:
                movie.missing_since = now
                marked += 1
        s.flush()
        return marked

    @staticmethod
    def _upsert_states(
        s: Session,
        snapshot: Snapshot,
        scan_id: int,
        movies_by_jid: dict[str, Movie],
        users_by_jid: dict[str, User],
        now: datetime,
    ) -> int:
        """Write the states the snapshot holds. Users with no states (failed) are untouched."""
        existing = {(st.movie_id, st.user_id): st for st in s.scalars(select(UserItemState)).all()}
        written = 0
        for rec in snapshot.states:
            movie = movies_by_jid.get(rec.jellyfin_item_id)
            user = users_by_jid.get(rec.user_id)
            if movie is None or user is None:
                continue
            key = (movie.id, user.id)
            row = existing.get(key)
            if row is None:
                row = UserItemState(movie_id=movie.id, user_id=user.id)
                s.add(row)
                existing[key] = row
            row.played = rec.played
            row.play_count = rec.play_count
            row.is_favorite = rec.is_favorite
            row.resume_ticks = rec.resume_ticks
            row.last_played_at = rec.last_played_at
            row.last_played_raw = rec.last_played_raw
            row.observed_at = now
            row.scan_id = scan_id
            written += 1
        s.flush()
        return written

    # -- Radarr --------------------------------------------------------------------------

    def save_radarr(self, snapshot: RadarrSnapshot, scan_id: int) -> RadarrSaveResult:
        """Upsert each instance's movies and link them to Jellyfin movies by TMDB, then IMDB.

        Matching uses every movie in the database, not only this scan's, so a title Jellyfin
        has not re-reported still links. A failed instance leaves its rows untouched.
        """
        with self.session() as s:
            if s.get(ScanRun, scan_id) is None:
                raise ValueError(f"scan {scan_id} does not exist; call start_scan first")
            now = snapshot.fetched_at
            by_tmdb: dict[str, Movie] = {}
            by_imdb: dict[str, Movie] = {}
            by_filename: dict[str, Movie] = {}
            for movie in s.scalars(select(Movie)).all():
                ids = movie.provider_ids or {}
                if ids.get("Tmdb"):
                    by_tmdb.setdefault(str(ids["Tmdb"]), movie)
                if ids.get("Imdb"):
                    by_imdb.setdefault(str(ids["Imdb"]), movie)
                for source in movie.media_sources:
                    if source.path:
                        by_filename.setdefault(_basename(source.path), movie)

            existing = {(r.instance, r.radarr_id): r for r in s.scalars(select(RadarrMovie)).all()}
            ok_instances = {i.name for i in snapshot.instances if i.status == "ok"}
            matched_per_instance: dict[str, int] = dict.fromkeys(ok_instances, 0)
            seen: set[tuple[str, int]] = set()
            written = matched = 0
            for rec in snapshot.movies:
                key = (rec.instance, rec.radarr_id)
                seen.add(key)
                row = existing.get(key)
                if row is None:
                    row = RadarrMovie(
                        instance=rec.instance, radarr_id=rec.radarr_id, first_seen_at=now
                    )
                    s.add(row)
                    existing[key] = row
                for field in (
                    "title",
                    "year",
                    "tmdb_id",
                    "imdb_id",
                    "added_at",
                    "added_raw",
                    "monitored",
                    "has_file",
                    "size_on_disk",
                    "file_path",
                    "file_size",
                    "file_added_at",
                    "file_added_raw",
                    "quality_name",
                    "resolution",
                    "tags",
                    "popularity",
                    "tmdb_votes",
                    "tmdb_rating",
                    "imdb_votes",
                    "imdb_rating",
                ):
                    setattr(row, field, getattr(rec, field))
                row.last_seen_scan_id = scan_id
                row.missing_since = None

                match = by_tmdb.get(str(rec.tmdb_id)) if rec.tmdb_id else None
                how = "tmdb" if match else None
                if match is None and rec.imdb_id:
                    match = by_imdb.get(rec.imdb_id)
                    how = "imdb" if match else None
                if match is None and rec.file_path:
                    # IDs disagree or are absent: fall back to the file's name. A match here
                    # means Jellyfin and Radarr identified the same file as different films.
                    match = by_filename.get(_basename(rec.file_path))
                    how = "filename" if match else None
                row.movie_id = match.id if match else None
                row.matched_by = how
                written += 1
                if match:
                    matched += 1
                    matched_per_instance[rec.instance] += 1

            # Rows from an instance that answered but no longer lists the movie: missing.
            for key, row in existing.items():
                if key[0] in ok_instances and key not in seen and row.missing_since is None:
                    row.missing_since = now

            for inst in snapshot.instances:
                s.add(
                    RadarrRun(
                        scan_id=scan_id,
                        instance=inst.name,
                        status=inst.status,
                        version=inst.version,
                        movie_count=inst.movie_count,
                        matched_count=matched_per_instance.get(inst.name, 0),
                        error=inst.error,
                        fetched_at=now,
                    )
                )
            s.commit()
            return RadarrSaveResult(
                movies_written=written, matched=matched, unmatched=written - matched
            )

    # -- Shows (Jellyfin series / seasons / episodes) --------------------------------------

    def save_shows(self, snapshot: ShowsSnapshot, scan_id: int) -> ShowsSaveResult:
        """Save a TV snapshot under the same evidence rules as save_snapshot.

        Episode states are written with a bulk upsert (hundreds of thousands of rows); users
        whose request failed produced no states and so keep their old rows. After saving,
        Sonarr series are matched to Jellyfin series by TVDB id, then IMDb, then folder name.
        """
        with self.session() as s:
            if s.get(ScanRun, scan_id) is None:
                raise ValueError(f"scan {scan_id} does not exist; call start_scan first")
            now = snapshot.fetched_at
            result = ShowsSaveResult()
            users_by_jid = {u.jellyfin_id: u for u in s.scalars(select(User)).all()}
            libs_by_jid = {lib.jellyfin_id: lib for lib in s.scalars(select(Library)).all()}
            for rec in snapshot.libraries:
                if rec.jellyfin_id not in libs_by_jid:
                    lib = Library(jellyfin_id=rec.jellyfin_id, name=rec.name)
                    s.add(lib)
                    libs_by_jid[rec.jellyfin_id] = lib
                libs_by_jid[rec.jellyfin_id].name = rec.name
                libs_by_jid[rec.jellyfin_id].last_seen_scan_id = scan_id
            s.flush()
            observed = {c.library_id for c in snapshot.coverage if c.status is CoverageStatus.OK}

            # Series
            existing = {x.jellyfin_id: x for x in s.scalars(select(Series)).all()}
            present: set[str] = set()
            for rec in snapshot.series:
                present.add(rec.jellyfin_id)
                row = existing.get(rec.jellyfin_id)
                if row is None:
                    row = Series(jellyfin_id=rec.jellyfin_id, title=rec.title, first_seen_at=now)
                    s.add(row)
                    existing[rec.jellyfin_id] = row
                    result.series_new += 1
                else:
                    result.series_updated += 1
                row.title = rec.title
                row.year = rec.year
                row.provider_ids = dict(rec.provider_ids)
                row.path = rec.path
                row.date_created = rec.date_created
                row.date_created_raw = rec.date_created_raw
                row.last_seen_scan_id = scan_id
                row.missing_since = None
            s.flush()
            # Library links: same rules as movies (observed libraries; absent series keep links)
            observed_db = {libs_by_jid[j].id for j in observed if j in libs_by_jid}
            if observed_db:
                current = {
                    (sl.series_id, sl.library_id)
                    for sl in s.scalars(
                        select(SeriesLibrary).where(SeriesLibrary.library_id.in_(observed_db))
                    ).all()
                }
                wanted = {
                    (existing[r.jellyfin_id].id, libs_by_jid[lib].id)
                    for r in snapshot.series
                    for lib in r.library_ids
                    if lib in observed and lib in libs_by_jid
                }
                for sid, lid in wanted - current:
                    s.add(SeriesLibrary(series_id=sid, library_id=lid))
                present_db = {existing[j].id for j in present}
                for sid, lid in current - wanted:
                    if sid in present_db:
                        link = s.get(SeriesLibrary, (sid, lid))
                        if link is not None:
                            s.delete(link)
                s.flush()
            if snapshot.complete and observed_db:
                for row in s.scalars(select(Series).where(Series.missing_since.is_(None))).all():
                    if row.jellyfin_id in present:
                        continue
                    links = {
                        sl.library_id
                        for sl in s.scalars(
                            select(SeriesLibrary).where(SeriesLibrary.series_id == row.id)
                        ).all()
                    }
                    if links and links <= observed_db:
                        row.missing_since = now
                        result.series_marked_missing += 1

            # Seasons and episodes (ids come from the details pass; absent ones marked missing)
            seasons_by_jid = {x.jellyfin_id: x for x in s.scalars(select(Season)).all()}
            for rec in snapshot.seasons:
                series_row = existing.get(rec.series_jellyfin_id)
                if series_row is None:
                    continue
                row = seasons_by_jid.get(rec.jellyfin_id)
                if row is None:
                    row = Season(
                        jellyfin_id=rec.jellyfin_id, series_id=series_row.id, name=rec.name
                    )
                    s.add(row)
                    seasons_by_jid[rec.jellyfin_id] = row
                row.series_id = series_row.id
                row.season_number = rec.season_number
                row.name = rec.name
                row.last_seen_scan_id = scan_id
                row.missing_since = None
            s.flush()
            episodes_by_jid = {x.jellyfin_id: x for x in s.scalars(select(Episode)).all()}
            for rec in snapshot.episodes:
                series_row = existing.get(rec.series_jellyfin_id)
                if series_row is None:
                    continue
                row = episodes_by_jid.get(rec.jellyfin_id)
                if row is None:
                    row = Episode(
                        jellyfin_id=rec.jellyfin_id,
                        series_id=series_row.id,
                        name=rec.name,
                        first_seen_at=now,
                    )
                    s.add(row)
                    episodes_by_jid[rec.jellyfin_id] = row
                    result.episodes_new += 1
                season_row = seasons_by_jid.get(rec.season_jellyfin_id or "")
                row.series_id = series_row.id
                row.season_id = season_row.id if season_row else None
                row.season_number = rec.season_number
                row.episode_number = rec.episode_number
                row.name = rec.name
                row.premiere_date = rec.premiere_date
                row.date_created = rec.date_created
                row.last_seen_scan_id = scan_id
                row.missing_since = None
            s.flush()
            if snapshot.complete and observed_db:
                present_eps = {e.jellyfin_id for e in snapshot.episodes}
                # An absent episode is missing if its series is still here (it was removed
                # from the series) or its series was itself just marked missing.
                judged_series = {existing[j].id for j in present} | {
                    row.id for row in existing.values() if row.missing_since is not None
                }
                for row in s.scalars(select(Episode).where(Episode.missing_since.is_(None))).all():
                    if row.jellyfin_id not in present_eps and row.series_id in judged_series:
                        row.missing_since = now

            # Series states (small): ORM upsert
            series_states = {
                (st.series_id, st.user_id): st for st in s.scalars(select(UserSeriesState)).all()
            }
            for rec in snapshot.series_states:
                series_row = existing.get(rec.series_jellyfin_id)
                user = users_by_jid.get(rec.user_id)
                if series_row is None or user is None:
                    continue
                key = (series_row.id, user.id)
                row = series_states.get(key)
                if row is None:
                    row = UserSeriesState(series_id=series_row.id, user_id=user.id)
                    s.add(row)
                    series_states[key] = row
                row.is_favorite = rec.is_favorite
                row.played_percentage = rec.played_percentage
                row.unplayed_item_count = rec.unplayed_item_count
                row.observed_at = now
                row.scan_id = scan_id
            s.flush()

            # Episode states (large): Core bulk upsert in chunks
            rows = []
            for rec in snapshot.episode_states:
                ep = episodes_by_jid.get(rec.episode_jellyfin_id)
                user = users_by_jid.get(rec.user_id)
                if ep is None or user is None:
                    continue
                rows.append(
                    {
                        "episode_id": ep.id,
                        "user_id": user.id,
                        "played": rec.played,
                        "play_count": rec.play_count,
                        "resume_ticks": rec.resume_ticks,
                        "last_played_at": rec.last_played_at,
                        "last_played_raw": rec.last_played_raw,
                        "observed_at": now,
                        "scan_id": scan_id,
                    }
                )
            # SQLite allows at most 32,766 bound parameters per statement; nine columns per
            # row means a chunk must stay under ~3,600 rows. 5,000 failed on the real scan.
            table = UserEpisodeState.__table__
            for i in range(0, len(rows), EPISODE_STATE_CHUNK):
                chunk = rows[i : i + EPISODE_STATE_CHUNK]
                stmt = sqlite_insert(table).values(chunk)
                stmt = stmt.on_conflict_do_update(
                    index_elements=["episode_id", "user_id"],
                    set_={
                        c: getattr(stmt.excluded, c)
                        for c in (
                            "played",
                            "play_count",
                            "resume_ticks",
                            "last_played_at",
                            "last_played_raw",
                            "observed_at",
                            "scan_id",
                        )
                    },
                )
                s.execute(stmt)
            result.episode_states_written = len(rows)

            result.matched_sonarr = self._match_sonarr(s, existing)
            s.add(
                ShowsRun(
                    scan_id=scan_id,
                    status="complete" if snapshot.complete else "partial",
                    fetched_at=now,
                    coverage=[c.model_dump(mode="json") for c in snapshot.coverage],
                    warnings=list(snapshot.warnings),
                    series_count=len(snapshot.series),
                    episode_count=len(snapshot.episodes),
                    state_count=len(rows),
                )
            )
            s.commit()
            return result

    @staticmethod
    def _match_sonarr(s: Session, series_by_jid: dict[str, Series]) -> int:
        """Link every Sonarr series to a Jellyfin series by TVDB id, then IMDb, then folder."""
        by_tvdb: dict[str, Series] = {}
        by_imdb: dict[str, Series] = {}
        by_folder: dict[str, Series] = {}
        for row in series_by_jid.values():
            ids = row.provider_ids or {}
            if ids.get("Tvdb"):
                by_tvdb.setdefault(str(ids["Tvdb"]), row)
            if ids.get("Imdb"):
                by_imdb.setdefault(str(ids["Imdb"]), row)
            if row.path:
                by_folder.setdefault(_basename(row.path), row)
        matched = 0
        for sonarr in s.scalars(select(SonarrSeries)).all():
            match = by_tvdb.get(str(sonarr.tvdb_id)) if sonarr.tvdb_id else None
            how = "tvdb" if match else None
            if match is None and sonarr.imdb_id:
                match = by_imdb.get(sonarr.imdb_id)
                how = "imdb" if match else None
            if match is None and sonarr.path:
                match = by_folder.get(_basename(sonarr.path))
                how = "folder" if match else None
            sonarr.series_id = match.id if match else None
            sonarr.matched_by = how
            if match:
                matched += 1
        s.flush()
        return matched

    # -- Sonarr --------------------------------------------------------------------------

    def save_sonarr(self, snapshot: SonarrSnapshot, scan_id: int) -> SonarrSaveResult:
        """Upsert series and seasons by Sonarr ID. A failed fetch records a run and changes
        no rows; a season whose files were not observed keeps its previous import dates."""
        with self.session() as s:
            if s.get(ScanRun, scan_id) is None:
                raise ValueError(f"scan {scan_id} does not exist; call start_scan first")
            now = snapshot.fetched_at
            result = SonarrSaveResult()
            if snapshot.status == "ok":
                existing = {r.sonarr_id: r for r in s.scalars(select(SonarrSeries)).all()}
                seen: set[int] = set()
                for rec in snapshot.series:
                    seen.add(rec.sonarr_id)
                    row = existing.get(rec.sonarr_id)
                    if row is None:
                        row = SonarrSeries(
                            sonarr_id=rec.sonarr_id, title=rec.title, first_seen_at=now
                        )
                        s.add(row)
                        existing[rec.sonarr_id] = row
                        result.series_new += 1
                    else:
                        result.series_updated += 1
                    for field in (
                        "title",
                        "year",
                        "tvdb_id",
                        "imdb_id",
                        "path",
                        "series_type",
                        "status",
                        "ended",
                        "monitored",
                        "added_at",
                        "added_raw",
                        "tags",
                        "votes",
                        "rating",
                        "last_season_number",
                    ):
                        setattr(row, field, getattr(rec, field))
                    row.last_seen_scan_id = scan_id
                    row.missing_since = None
                for sonarr_id, row in existing.items():
                    if sonarr_id not in seen and row.missing_since is None:
                        row.missing_since = now
                        result.series_marked_missing += 1
                s.flush()

                seasons_by_key = {
                    (x.sonarr_series_id, x.season_number): x
                    for x in s.scalars(select(SonarrSeason)).all()
                }
                seen_seasons: set[tuple[int, int]] = set()
                for rec in snapshot.seasons:
                    series_row = existing[rec.sonarr_series_id]
                    key = (series_row.id, rec.season_number)
                    seen_seasons.add(key)
                    row = seasons_by_key.get(key)
                    if row is None:
                        row = SonarrSeason(
                            sonarr_series_id=series_row.id, season_number=rec.season_number
                        )
                        s.add(row)
                        seasons_by_key[key] = row
                    for field in (
                        "monitored",
                        "episode_count",
                        "total_episode_count",
                        "episode_file_count",
                        "size_on_disk",
                        "previous_airing",
                        "next_airing",
                    ):
                        setattr(row, field, getattr(rec, field))
                    if rec.files_observed:
                        row.earliest_file_added_at = rec.earliest_file_added_at
                        row.latest_file_added_at = rec.latest_file_added_at
                    row.files_observed = rec.files_observed
                    row.last_seen_scan_id = scan_id
                    row.missing_since = None
                    result.seasons_written += 1
                for key, row in seasons_by_key.items():
                    if (
                        key not in seen_seasons
                        and row.missing_since is None
                        and key[0] in {existing[x].id for x in seen}
                    ):
                        row.missing_since = now
                s.flush()
                # Match here too: on a fresh database Sonarr is saved after the shows, and
                # the first scan would otherwise link nothing until the next one.
                jellyfin_series = s.scalars(select(Series).where(Series.missing_since.is_(None)))
                result.matched = self._match_sonarr(s, {r.jellyfin_id: r for r in jellyfin_series})

            s.add(
                SonarrRun(
                    scan_id=scan_id,
                    status=snapshot.status,
                    version=snapshot.version,
                    series_count=len(snapshot.series),
                    season_count=len(snapshot.seasons),
                    error=snapshot.error,
                    fetched_at=now,
                )
            )
            s.commit()
            return result

    # -- Radarr tags ----------------------------------------------------------------------

    def radarr_rows(self) -> list[RadarrMovie]:
        """Every Radarr row with its linked movie's Jellyfin ID available via `.movie`."""
        with self.session() as s:
            return s.scalars(
                select(RadarrMovie)
                .options(selectinload(RadarrMovie.movie))  # loaded before the session closes
                .where(RadarrMovie.missing_since.is_(None))
            ).all()

    def set_radarr_tags(self, instance: str, radarr_id: int, tags: list[str]) -> None:
        with self.session() as s:
            row = s.scalar(
                select(RadarrMovie).where(
                    RadarrMovie.instance == instance, RadarrMovie.radarr_id == radarr_id
                )
            )
            if row is not None:
                row.tags = sorted(tags)
                s.commit()

    def add_tag_actions(self, actions: list[RadarrTagAction]) -> None:
        with self.session() as s:
            s.add_all(actions)
            s.commit()

    def tag_actions(self, limit: int = 50) -> list[RadarrTagAction]:
        with self.session() as s:
            return s.scalars(
                select(RadarrTagAction).order_by(RadarrTagAction.id.desc()).limit(limit)
            ).all()

    # -- Sonarr season marks (V0.2 M4) ---------------------------------------------------

    def season_journal_state(self) -> "SeasonJournalState":
        """What the journal says the toolkit did in Sonarr, reduced to the latest action."""
        state = SeasonJournalState()
        with self.session() as s:
            rows = s.scalars(
                select(SonarrSeasonAction)
                .where(SonarrSeasonAction.ok)
                .order_by(SonarrSeasonAction.id)
            ).all()
        for a in rows:
            if a.season_number is not None:
                key = (a.sonarr_id, a.season_number)
                state.known.add(key)
                if a.action == "unmonitor":
                    state.unmonitored_by_toolkit.add(key)
                elif a.action == "monitor":
                    state.unmonitored_by_toolkit.discard(key)
            elif a.action == "tag_add":
                state.tagged_by_toolkit.add(a.sonarr_id)
            elif a.action == "tag_remove":
                state.tagged_by_toolkit.discard(a.sonarr_id)
        return state

    def add_season_actions(self, actions: list[SonarrSeasonAction]) -> None:
        with self.session() as s:
            links = dict(
                s.execute(
                    select(SonarrSeries.sonarr_id, SonarrSeries.series_id).where(
                        SonarrSeries.series_id.is_not(None)
                    )
                ).all()
            )
            for a in actions:
                a.series_id = links.get(a.sonarr_id)
            s.add_all(actions)
            s.commit()

    def season_actions(self, limit: int = 50) -> list[SonarrSeasonAction]:
        with self.session() as s:
            return s.scalars(
                select(SonarrSeasonAction).order_by(SonarrSeasonAction.id.desc()).limit(limit)
            ).all()

    def set_sonarr_season_monitored(self, sonarr_id: int, season_number: int, on: bool) -> None:
        """Mirror a monitoring change so the next report sees it before a rescan."""
        with self.session() as s:
            row = s.scalar(
                select(SonarrSeason)
                .join(SonarrSeries)
                .where(
                    SonarrSeries.sonarr_id == sonarr_id, SonarrSeason.season_number == season_number
                )
            )
            if row is not None:
                row.monitored = on
                s.commit()

    def set_sonarr_series_tags(self, sonarr_id: int, tags: list[str]) -> None:
        with self.session() as s:
            row = s.scalar(select(SonarrSeries).where(SonarrSeries.sonarr_id == sonarr_id))
            if row is not None:
                row.tags = list(tags)
                s.commit()

    # -- watchlists (decision 0019) -------------------------------------------------------

    def save_watchlists(self, snapshot: WatchlistSnapshot, scan_id: int) -> int:
        """Replace the watchlist rows of every user whose list was fetched; a user whose
        request failed keeps the rows of the previous scan. Returns the rows written."""
        with self.session() as s:
            users = {u.jellyfin_id: u for u in s.scalars(select(User)).all()}
            fetched = [users[j].id for j in snapshot.fetched_users if j in users]
            if fetched:
                s.execute(delete(WatchlistItem).where(WatchlistItem.user_id.in_(fetched)))
            written = 0
            for rec in snapshot.items:
                user = users.get(rec.user_id)
                if user is None:
                    continue
                s.add(
                    WatchlistItem(
                        user_id=user.id,
                        jellyfin_item_id=rec.item_id,
                        item_type=rec.item_type,
                        title=rec.title,
                        observed_at=snapshot.fetched_at,
                        scan_id=scan_id,
                    )
                )
                written += 1
            s.commit()
            return written

    # -- Jellyfin collection journal (decision 0017) -------------------------------------

    def add_collection_actions(self, actions: list[JellyfinCollectionAction]) -> None:
        with self.session() as s:
            s.add_all(actions)
            s.commit()

    def collection_actions(self, limit: int = 50) -> list[JellyfinCollectionAction]:
        with self.session() as s:
            return s.scalars(
                select(JellyfinCollectionAction)
                .order_by(JellyfinCollectionAction.id.desc())
                .limit(limit)
            ).all()

    # -- lookup --------------------------------------------------------------------------

    def find_series(self, query: str) -> Series:
        """Resolve a Jellyfin series id or an exact (case-insensitive) title to one series."""
        with self.session() as s:
            by_id = s.scalar(select(Series).where(Series.jellyfin_id == query))
            if by_id is not None:
                return by_id
            matches = s.scalars(
                select(Series).where(func.lower(Series.title) == query.strip().lower())
            ).all()
            if len(matches) == 1:
                return matches[0]
            if not matches:
                like = s.scalars(
                    select(Series).where(Series.title.ilike(f"%{query.strip()}%")).limit(8)
                ).all()
                hint = (
                    " Did you mean: "
                    + "; ".join(f"{m.title} ({m.year}) [{m.jellyfin_id}]" for m in like)
                    if like
                    else ""
                )
                raise LookupError(f"No series titled {query!r}.{hint}")
            options = "; ".join(f"{m.title} ({m.year}) [{m.jellyfin_id}]" for m in matches)
            raise LookupError(f"{len(matches)} series are titled {query!r}; use the ID: {options}")

    def find_movie(self, query: str) -> Movie:
        """Resolve a Jellyfin item ID or an exact (case-insensitive) title to one movie.

        Raises LookupError with the candidates when the title is ambiguous or unknown.
        """
        with self.session() as s:
            by_id = s.scalar(select(Movie).where(Movie.jellyfin_item_id == query))
            if by_id is not None:
                return by_id
            matches = s.scalars(
                select(Movie).where(func.lower(Movie.title) == query.strip().lower())
            ).all()
            if len(matches) == 1:
                return matches[0]
            if not matches:
                like = s.scalars(
                    select(Movie).where(Movie.title.ilike(f"%{query.strip()}%")).limit(8)
                ).all()
                hint = (
                    " Did you mean: "
                    + "; ".join(f"{m.title} ({m.year}) [{m.jellyfin_item_id}]" for m in like)
                    if like
                    else ""
                )
                raise LookupError(f"No movie titled {query!r}.{hint}")
            options = "; ".join(f"{m.title} ({m.year}) [{m.jellyfin_item_id}]" for m in matches)
            raise LookupError(f"{len(matches)} movies are titled {query!r}; use the ID: {options}")

    # -- exclusions ----------------------------------------------------------------------

    def add_exclusion(
        self,
        jellyfin_item_id: str,
        kind: ExclusionKind,
        reason: str | None = None,
        expires_at: datetime | None = None,
    ) -> int:
        """Record a keep rule or snooze for a movie. Toolkit state only."""
        with self.session() as s:
            movie = s.scalar(select(Movie).where(Movie.jellyfin_item_id == jellyfin_item_id))
            if movie is None:
                raise ValueError(f"no movie with Jellyfin ID {jellyfin_item_id!r}")
            row = Exclusion(
                movie_id=movie.id,
                kind=kind,
                reason=reason,
                created_at=datetime.now(UTC),
                expires_at=expires_at,
            )
            s.add(row)
            s.commit()
            return row.id

    def _season(self, s: Session, series_jellyfin_id: str, season_number: int) -> Season:
        row = s.scalar(
            select(Season)
            .join(Series)
            .where(Series.jellyfin_id == series_jellyfin_id, Season.season_number == season_number)
        )
        if row is None:
            raise ValueError(
                f"series {series_jellyfin_id!r} has no season {season_number} in Jellyfin"
            )
        return row

    def add_season_exclusion(
        self,
        series_jellyfin_id: str,
        season_number: int,
        kind: ExclusionKind,
        reason: str | None = None,
        expires_at: datetime | None = None,
    ) -> int:
        """Record a keep rule or snooze for one season. Toolkit state only."""
        with self.session() as s:
            season = self._season(s, series_jellyfin_id, season_number)
            row = SeasonExclusion(
                season_id=season.id,
                kind=kind,
                reason=reason,
                created_at=datetime.now(UTC),
                expires_at=expires_at,
            )
            s.add(row)
            s.commit()
            return row.id

    def remove_season_exclusions(self, series_jellyfin_id: str, season_number: int) -> int:
        with self.session() as s:
            season = self._season(s, series_jellyfin_id, season_number)
            rows = s.scalars(
                select(SeasonExclusion).where(
                    SeasonExclusion.season_id == season.id, SeasonExclusion.removed_at.is_(None)
                )
            ).all()
            for row in rows:
                row.removed_at = datetime.now(UTC)
            s.commit()
            return len(rows)

    def remove_exclusions(self, jellyfin_item_id: str) -> int:
        """Mark every active exclusion for the movie as removed (never deleted)."""
        with self.session() as s:
            movie = s.scalar(select(Movie).where(Movie.jellyfin_item_id == jellyfin_item_id))
            if movie is None:
                raise ValueError(f"no movie with Jellyfin ID {jellyfin_item_id!r}")
            rows = s.scalars(
                select(Exclusion).where(
                    Exclusion.movie_id == movie.id, Exclusion.removed_at.is_(None)
                )
            ).all()
            for row in rows:
                row.removed_at = datetime.now(UTC)
            s.commit()
            return len(rows)

    # -- reading -------------------------------------------------------------------------

    def latest_scan(self) -> ScanRun | None:
        with self.session() as s:
            return s.scalar(select(ScanRun).order_by(ScanRun.id.desc()).limit(1))

    def counts(self) -> dict[str, int]:
        with self.session() as s:
            return {
                table.name: s.scalar(select(func.count()).select_from(table))
                for table in Base.metadata.sorted_tables
            }
