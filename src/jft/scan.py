"""Fetch a snapshot of movies and per-user watch state from Jellyfin.

The snapshot records what was asked and what came back for every user x library pair.
A failed request is a coverage gap, never "zero movies": callers must check `coverage`
before treating an absent state as "not watched".
"""

from collections.abc import Callable
from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field

from jft.jellyfin.client import JellyfinClient, JellyfinError, collect_movies
from jft.jellyfin.models import MediaSource, MovieItem, User, VirtualFolder
from jft.timeutil import parse_jellyfin_time

MOVIE_COLLECTION = "movies"
SHOWS_COLLECTION = "tvshows"


class CoverageStatus(StrEnum):
    OK = "ok"
    FAILED = "failed"
    NO_ACCESS = "no_access"  # the user's Jellyfin policy doesn't include this library


class ServerRecord(BaseModel):
    jellyfin_id: str
    name: str
    version: str


class UserRecord(BaseModel):
    jellyfin_id: str
    name: str
    is_administrator: bool
    is_disabled: bool


class LibraryRecord(BaseModel):
    jellyfin_id: str
    name: str


class MediaSourceRecord(BaseModel):
    jellyfin_source_id: str
    path: str | None
    size_bytes: int | None
    container: str | None
    video_codec: str | None
    width: int | None
    height: int | None


class MovieRecord(BaseModel):
    jellyfin_item_id: str
    library_ids: list[str]  # a movie can be in more than one library
    title: str
    year: int | None
    provider_ids: dict[str, str | None]
    location_type: str | None
    date_created: datetime | None
    date_created_raw: str | None
    media_sources: list[MediaSourceRecord]


class UserItemStateRecord(BaseModel):
    jellyfin_item_id: str
    user_id: str
    played: bool
    play_count: int
    is_favorite: bool
    resume_ticks: int
    last_played_at: datetime | None
    last_played_raw: str | None


class CoverageRecord(BaseModel):
    user_id: str
    library_id: str
    status: CoverageStatus
    item_count: int = 0
    reported_total: int | None = None
    error: str | None = None


class Snapshot(BaseModel):
    fetched_at: datetime
    server: ServerRecord
    users: list[UserRecord]
    libraries: list[LibraryRecord]
    movies: list[MovieRecord]
    states: list[UserItemStateRecord]
    coverage: list[CoverageRecord]
    warnings: list[str] = Field(default_factory=list)

    @property
    def complete(self) -> bool:
        """True when no user x library request failed."""
        return all(c.status is not CoverageStatus.FAILED for c in self.coverage)


def _media_source_record(source: MediaSource) -> MediaSourceRecord:
    video = next((s for s in source.media_streams if s.type == "Video"), None)
    return MediaSourceRecord(
        jellyfin_source_id=source.id,
        path=source.path,
        size_bytes=source.size,
        container=source.container,
        video_codec=video.codec if video else None,
        width=video.width if video else None,
        height=video.height if video else None,
    )


def _movie_record(item: MovieItem, library_id: str) -> MovieRecord:
    return MovieRecord(
        jellyfin_item_id=item.id,
        library_ids=[library_id],
        title=item.name,
        year=item.production_year,
        provider_ids=item.provider_ids,
        location_type=item.location_type,
        date_created=parse_jellyfin_time(item.date_created),
        date_created_raw=item.date_created,
        media_sources=[_media_source_record(s) for s in item.media_sources],
    )


def _state_record(item: MovieItem, user: User) -> UserItemStateRecord | None:
    data = item.user_data
    if data is None:
        return None
    return UserItemStateRecord(
        jellyfin_item_id=item.id,
        user_id=user.id,
        played=data.played,
        play_count=data.play_count,
        is_favorite=data.is_favorite,
        resume_ticks=data.playback_position_ticks,
        last_played_at=parse_jellyfin_time(data.last_played_date),
        last_played_raw=data.last_played_date,
    )


class _CountMismatch(Exception):
    def __init__(self, item_count: int, reported_total: int):
        super().__init__(f"received {item_count} unique items but server reported {reported_total}")
        self.item_count = item_count
        self.reported_total = reported_total


def select_libraries(
    folders: list[VirtualFolder], selection: Literal["all"] | list[str]
) -> tuple[list[VirtualFolder], list[str]]:
    """Pick the libraries to scan and explain anything skipped.

    "all" means every library of type "movies"; mixed-content libraries (no type) are
    skipped with a warning because they may hold movies. A list of names selects exactly
    those: movies, mixed-content (Movie items only) and, since V0.2, `tvshows` libraries,
    which the shows scan handles. Music and other types are never scanned.
    """
    warnings: list[str] = []
    if selection == "all":
        chosen = [f for f in folders if f.collection_type == MOVIE_COLLECTION]
        warnings.extend(
            f"Skipped mixed-content library {f.name!r}; name it in policy.libraries to scan it"
            for f in folders
            if f.collection_type is None
        )
        return chosen, warnings

    by_name = {f.name: f for f in folders}
    chosen = []
    for name in selection:
        folder = by_name.get(name)
        if folder is None:
            warnings.append(f"Library {name!r} in policy.libraries was not found on the server")
        elif folder.collection_type not in (MOVIE_COLLECTION, SHOWS_COLLECTION, None):
            warnings.append(
                f"Library {name!r} is a {folder.collection_type} library and was not scanned"
            )
        else:
            chosen.append(folder)
    return chosen, warnings


def movie_libraries(selected: list[VirtualFolder]) -> list[VirtualFolder]:
    return [f for f in selected if f.collection_type != SHOWS_COLLECTION]


def show_libraries(selected: list[VirtualFolder]) -> list[VirtualFolder]:
    return [f for f in selected if f.collection_type == SHOWS_COLLECTION]


def fetch_snapshot(
    client: JellyfinClient,
    progress: Callable[[str], None] | None = None,
    *,
    libraries: Literal["all"] | list[str] = "all",
) -> Snapshot:
    """Fetch everything V0.1 needs. Raises JellyfinError if server, users or libraries fail.

    `progress`, if given, receives one line per library and per user as the scan advances.
    `libraries` is the policy's library selection (see select_libraries).
    """

    def report(line: str) -> None:
        if progress is not None:
            progress(line)

    fetched_at = datetime.now(UTC)
    info = client.system_info()
    users = client.users()
    folders = client.virtual_folders()
    selected_all, warnings = select_libraries(folders, libraries)
    selected = movie_libraries(selected_all)  # tvshows libraries belong to the shows scan

    movies: dict[str, MovieRecord] = {}
    states: list[UserItemStateRecord] = []
    coverage: list[CoverageRecord] = []

    def note_movie(item: MovieItem, lib_id: str) -> None:
        """Record a movie with details, or link an already-known one to another library."""
        known = movies.get(item.id)
        if known is None:
            movies[item.id] = _movie_record(item, lib_id)
        elif lib_id not in known.library_ids:
            known.library_ids.append(lib_id)

    for library in selected:
        lib_id = library.item_id
        accessible = [u for u in users if u.can_access(lib_id)]
        coverage.extend(
            CoverageRecord(user_id=u.id, library_id=lib_id, status=CoverageStatus.NO_ACCESS)
            for u in users
            if not u.can_access(lib_id)
        )
        report(f"{library.name}: {len(accessible)} of {len(users)} users have access")

        # File and stream details are the same for every user, so fetch them once, with the
        # first user who succeeds (admins first). Everyone else gets the lighter request.
        accessible.sort(key=lambda u: not u.policy.is_administrator)
        have_details = False
        for n, user in enumerate(accessible, 1):
            details = not have_details
            try:
                items, reported_total = collect_movies(
                    client.iter_movies(user.id, lib_id, details=details)
                )
                if len(items) != reported_total:
                    # The library changed while paging; this user's view may be incomplete.
                    raise _CountMismatch(len(items), reported_total)
                if details:
                    for item in items:
                        note_movie(item, lib_id)
                    have_details = True
                else:
                    # A user can see movies the details user couldn't (e.g. parental controls).
                    unknown = [item.id for item in items if item.id not in movies]
                    if unknown:
                        for item in client.movies_by_id(user.id, lib_id, unknown):
                            note_movie(item, lib_id)
                    for item in items:
                        if item.id in movies:
                            note_movie(item, lib_id)  # link to this library too
            except (JellyfinError, _CountMismatch) as e:
                coverage.append(
                    CoverageRecord(
                        user_id=user.id,
                        library_id=lib_id,
                        status=CoverageStatus.FAILED,
                        item_count=getattr(e, "item_count", 0),
                        reported_total=getattr(e, "reported_total", None),
                        error=str(e),
                    )
                )
                report(f"  {n}/{len(accessible)} {user.name}: FAILED - {e}")
                continue

            for item in items:
                if item.id not in movies:
                    warnings.append(f"No details returned for item {item.id}; state skipped")
                    continue
                state = _state_record(item, user)
                if state is None:
                    warnings.append(f"No UserData for item {item.id} and user {user.id}")
                else:
                    states.append(state)

            coverage.append(
                CoverageRecord(
                    user_id=user.id,
                    library_id=lib_id,
                    status=CoverageStatus.OK,
                    item_count=len(items),
                    reported_total=reported_total,
                )
            )
            what = "movies with file details" if details else "watch states"
            report(f"  {n}/{len(accessible)} {user.name}: {len(items)} {what}")

    return Snapshot(
        fetched_at=fetched_at,
        server=ServerRecord(jellyfin_id=info.id, name=info.server_name, version=info.version),
        users=[
            UserRecord(
                jellyfin_id=u.id,
                name=u.name,
                is_administrator=u.policy.is_administrator,
                is_disabled=u.policy.is_disabled,
            )
            for u in users
        ],
        libraries=[LibraryRecord(jellyfin_id=f.item_id, name=f.name) for f in selected],
        movies=list(movies.values()),
        states=states,
        coverage=coverage,
        warnings=warnings,
    )
