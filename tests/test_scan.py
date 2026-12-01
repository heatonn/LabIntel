from datetime import UTC, datetime

import pytest

from conftest import (
    ADMIN_4K,
    ADMIN_MOVIES,
    API_KEY,
    BASE_URL,
    FAMILY_MOVIES,
    movie_item,
    seed_library,
)
from jft.jellyfin.client import JellyfinClient, JellyfinError
from jft.jellyfin.models import VirtualFolder
from jft.scan import (
    CoverageStatus,
    fetch_snapshot,
    movie_libraries,
    select_libraries,
    show_libraries,
)


@pytest.fixture
def library(fake_jellyfin):
    return seed_library(fake_jellyfin)


def snapshot(**kwargs):
    with JellyfinClient(BASE_URL, API_KEY) as client:
        return fetch_snapshot(client, **kwargs)


def coverage_of(snap, user_id, library_id):
    return next(c for c in snap.coverage if (c.user_id, c.library_id) == (user_id, library_id))


def test_movies_are_deduplicated_across_users(library):
    snap = snapshot()
    assert sorted(m.jellyfin_item_id for m in snap.movies) == ["m1", "m2", "m3"]
    assert len(snap.states) == 5  # admin: 3, family: 2, kids: 0


def test_only_movie_libraries_are_scanned(library):
    snap = snapshot()
    assert [lib.jellyfin_id for lib in snap.libraries] == ["lib-movies", "lib-4k"]
    assert any("Home Videos" in w for w in snap.warnings)


def test_coverage_distinguishes_no_access_from_success(library):
    snap = snapshot()
    assert coverage_of(snap, *ADMIN_MOVIES).status is CoverageStatus.OK
    assert coverage_of(snap, *FAMILY_MOVIES).status is CoverageStatus.OK
    assert coverage_of(snap, "u-family", "lib-4k").status is CoverageStatus.NO_ACCESS
    assert coverage_of(snap, "u-kids", "lib-movies").status is CoverageStatus.NO_ACCESS
    assert snap.complete


def test_per_user_state_is_kept_separately(library):
    states = {(s.user_id, s.jellyfin_item_id): s for s in snapshot().states}
    assert states[("u-admin", "m1")].play_count == 1
    assert not states[("u-admin", "m1")].is_favorite
    assert states[("u-family", "m1")].is_favorite
    assert states[("u-family", "m2")].resume_ticks == 12_000_000_000


def test_timestamps_are_utc_and_raw_is_kept(library):
    states = {(s.user_id, s.jellyfin_item_id): s for s in snapshot().states}
    m1 = states[("u-admin", "m1")]
    assert m1.last_played_at == datetime(2025, 11, 2, 20, 14, 7, 123456, tzinfo=UTC)
    assert m1.last_played_raw == "2025-11-02T20:14:07.1234567Z"
    assert states[("u-admin", "m2")].last_played_at is None


def test_media_source_details(library):
    movie = next(m for m in snapshot().movies if m.jellyfin_item_id == "m1")
    source = movie.media_sources[0]
    assert source.size_bytes == 19_756_849_152
    assert (source.video_codec, source.width, source.height) == ("hevc", 1920, 1080)
    assert movie.date_created == datetime(2023, 6, 14, 12, 34, 56, 123456, tzinfo=UTC)


def test_one_failed_user_is_a_coverage_gap_not_zero_movies(library):
    library.item_failures[FAMILY_MOVIES] = 500
    snap = snapshot()

    failed = coverage_of(snap, *FAMILY_MOVIES)
    assert failed.status is CoverageStatus.FAILED
    assert "500" in failed.error
    assert not snap.complete
    assert not any(s.user_id == "u-family" for s in snap.states)
    # Other users' data is still collected.
    assert coverage_of(snap, *ADMIN_MOVIES).status is CoverageStatus.OK
    assert {"m1", "m2"} <= {m.jellyfin_item_id for m in snap.movies}


def test_empty_library_is_ok_not_failed(library):
    library.items[ADMIN_4K] = []
    snap = snapshot()
    empty = coverage_of(snap, *ADMIN_4K)
    assert empty.status is CoverageStatus.OK
    assert empty.item_count == 0
    assert snap.complete


def test_count_mismatch_while_paging_is_a_failure(library):
    library.reported_totals[ADMIN_MOVIES] = 3
    snap = snapshot()
    mismatch = coverage_of(snap, *ADMIN_MOVIES)
    assert mismatch.status is CoverageStatus.FAILED
    assert mismatch.reported_total == 3
    assert not snap.complete


@pytest.mark.parametrize("path", ["/System/Info", "/Users", "/Library/VirtualFolders"])
def test_server_level_failure_fails_the_whole_scan(library, path):
    library.failures[path] = 500
    with pytest.raises(JellyfinError):
        snapshot()


def details_requests(fake):
    return [(p["userId"], p["parentId"]) for p in fake.item_requests() if "fields" in p]


def test_file_details_are_fetched_once_per_library(library):
    snapshot()
    assert details_requests(library) == [ADMIN_MOVIES, ADMIN_4K]
    light = [p for p in library.item_requests() if "fields" not in p]
    assert [(p["userId"], p["parentId"]) for p in light] == [FAMILY_MOVIES]


def test_admin_fetches_details_even_when_listed_later(library):
    library.users.reverse()
    snapshot()
    assert details_requests(library) == [ADMIN_MOVIES, ADMIN_4K]


def test_details_fall_back_to_next_user_when_first_fails(library):
    library.item_failures[ADMIN_MOVIES] = 500
    snap = snapshot()
    assert details_requests(library) == [ADMIN_MOVIES, FAMILY_MOVIES, ADMIN_4K]
    assert coverage_of(snap, *ADMIN_MOVIES).status is CoverageStatus.FAILED
    assert coverage_of(snap, *FAMILY_MOVIES).status is CoverageStatus.OK
    movie = next(m for m in snap.movies if m.jellyfin_item_id == "m1")
    assert movie.media_sources[0].size_bytes == 19_756_849_152


def test_movies_hidden_from_details_user_are_backfilled(library):
    library.items[FAMILY_MOVIES].append(movie_item("m9", Played=True, PlayCount=1))
    snap = snapshot()
    assert "m9" in {m.jellyfin_item_id for m in snap.movies}
    assert ("u-family", "m9") in {(s.user_id, s.jellyfin_item_id) for s in snap.states}
    [backfill] = [p for p in library.item_requests() if "ids" in p]
    assert (backfill["userId"], backfill["ids"]) == ("u-family", "m9")


def test_progress_reports_each_library_and_user(library):
    lines = []
    with JellyfinClient(BASE_URL, API_KEY) as client:
        fetch_snapshot(client, progress=lines.append)
    assert lines == [
        "Movies: 2 of 3 users have access",
        "  1/2 admin-user: 2 movies with file details",
        "  2/2 family-user: 2 watch states",
        "Movies 4K: 1 of 3 users have access",
        "  1/1 admin-user: 1 movies with file details",
    ]


def test_movie_seen_in_two_libraries_is_linked_to_both(library):
    library.items[ADMIN_4K].append(movie_item("m1"))  # m1 is in Movies and in Movies 4K
    snap = snapshot()
    m1 = next(m for m in snap.movies if m.jellyfin_item_id == "m1")
    assert sorted(m1.library_ids) == ["lib-4k", "lib-movies"]
    assert len([m for m in snap.movies if m.jellyfin_item_id == "m1"]) == 1


def test_light_request_still_links_known_movie_to_library(library):
    # family-user only gets a watch-state request for Movies; m1 must still link to lib-movies
    snap = snapshot()
    m1 = next(m for m in snap.movies if m.jellyfin_item_id == "m1")
    assert m1.library_ids == ["lib-movies"]


FOLDERS = [
    VirtualFolder(name="Movies", item_id="lib-movies", collection_type="movies"),
    VirtualFolder(name="Shows", item_id="lib-tv", collection_type="tvshows"),
    VirtualFolder(name="Oddities", item_id="lib-odd", collection_type=None),
]


def test_select_all_takes_movie_libraries_and_warns_about_mixed():
    chosen, warnings = select_libraries(FOLDERS, "all")
    assert [f.item_id for f in chosen] == ["lib-movies"]
    assert len(warnings) == 1 and "Oddities" in warnings[0]


def test_select_by_name_allows_mixed_libraries():
    chosen, warnings = select_libraries(FOLDERS, ["Movies", "Oddities"])
    assert [f.item_id for f in chosen] == ["lib-movies", "lib-odd"]
    assert warnings == []


def test_select_by_name_accepts_shows_and_reports_unknown_and_other_types():
    music = VirtualFolder(name="Music", item_id="lib-music", collection_type="music")
    chosen, warnings = select_libraries(FOLDERS + [music], ["Movies", "Shows", "Nope", "Music"])
    assert [f.item_id for f in chosen] == ["lib-movies", "lib-tv"]
    assert [f.item_id for f in movie_libraries(chosen)] == ["lib-movies"]
    assert [f.item_id for f in show_libraries(chosen)] == ["lib-tv"]
    assert any("Music" in w and "music" in w for w in warnings)
    assert any("Nope" in w and "not found" in w for w in warnings)


def test_movie_scan_ignores_selected_show_libraries(library):
    snap = snapshot(libraries=["Movies", "Shows"])
    assert [lib.jellyfin_id for lib in snap.libraries] == ["lib-movies"]


def test_policy_library_selection_limits_the_scan(library):
    snap = snapshot(libraries=["Movies 4K"])
    assert [lib.jellyfin_id for lib in snap.libraries] == ["lib-4k"]
    assert {m.jellyfin_item_id for m in snap.movies} == {"m3"}
    assert all(c.library_id == "lib-4k" for c in snap.coverage)
