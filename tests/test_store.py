from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from sqlalchemy.exc import StatementError

from conftest import (
    ADMIN_4K,
    ADMIN_MOVIES,
    API_KEY,
    BASE_URL,
    FAMILY_MOVIES,
    movie_item,
    seed_library,
)
from jft.db.schema import Movie, MovieLibrary, ScanRun, ScanStatus, User, UserItemState
from jft.db.store import Store
from jft.jellyfin.client import JellyfinClient
from jft.scan import fetch_snapshot


@pytest.fixture
def library(fake_jellyfin):
    return seed_library(fake_jellyfin)


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "test.db")


def snapshot():
    with JellyfinClient(BASE_URL, API_KEY) as client:
        return fetch_snapshot(client)


def save(store):
    scan_id = store.start_scan()
    return store.save_snapshot(snapshot(), scan_id)


def states_of(store, user_jid):
    with store.session() as s:
        user = s.scalar(select(User).where(User.jellyfin_id == user_jid))
        rows = s.scalars(select(UserItemState).where(UserItemState.user_id == user.id)).all()
        return {s.get(Movie, r.movie_id).jellyfin_item_id: r for r in rows}


def movie(store, jid):
    with store.session() as s:
        return s.scalar(select(Movie).where(Movie.jellyfin_item_id == jid))


# -- time handling -------------------------------------------------------------------


def test_datetimes_round_trip_as_aware_utc(store):
    when = datetime(2025, 11, 2, 20, 14, 7, tzinfo=UTC)
    with store.session() as s:
        s.add(Movie(jellyfin_item_id="x", title="x", first_seen_at=when, date_created=when))
        s.commit()
    row = movie(store, "x")
    assert row.date_created == when
    assert row.date_created.tzinfo is not None


def test_naive_datetime_is_rejected(store):
    # SQLAlchemy wraps the column type's ValueError in a StatementError.
    with store.session() as s, pytest.raises(StatementError, match="naive"):
        s.add(Movie(jellyfin_item_id="x", title="x", first_seen_at=datetime(2025, 1, 1)))
        s.commit()


# -- saving --------------------------------------------------------------------------


def test_first_save_writes_everything(library, store):
    result = save(store)
    assert result.status is ScanStatus.COMPLETE
    assert (result.movies_new, result.movies_updated, result.states_written) == (3, 0, 5)
    counts = store.counts()
    assert counts["movies"] == 3
    assert counts["media_sources"] == 3
    assert counts["user_item_states"] == 5  # admin: 3, family: 2
    assert counts["users"] == 3
    assert counts["libraries"] == 2
    assert counts["movie_libraries"] == 3


def test_saving_twice_changes_nothing_but_scan_runs(library, store):
    save(store)
    before = store.counts()
    result = save(store)
    after = store.counts()
    assert (result.movies_new, result.movies_updated) == (0, 3)
    before.pop("scan_runs"), after.pop("scan_runs")
    assert before == after
    assert store.latest_scan().id == 2


def test_failed_user_keeps_old_states(library, store):
    save(store)
    old = states_of(store, "u-family")
    assert old["m1"].is_favorite and old["m1"].scan_id == 1

    library.item_failures[FAMILY_MOVIES] = 500
    result = save(store)

    assert result.status is ScanStatus.PARTIAL
    assert result.users_kept == 1
    kept = states_of(store, "u-family")
    assert kept["m1"].is_favorite and kept["m1"].scan_id == 1  # untouched
    assert states_of(store, "u-admin")["m1"].scan_id == 2  # admin was refreshed


def test_state_changes_are_applied(library, store):
    save(store)
    library.items[ADMIN_MOVIES][1] = movie_item(
        "m2", Played=True, PlayCount=1, LastPlayedDate="2026-01-05T10:00:00.0000000Z"
    )
    save(store)
    m2 = states_of(store, "u-admin")["m2"]
    assert m2.played and m2.last_played_at == datetime(2026, 1, 5, 10, tzinfo=UTC)


def test_removed_movie_is_marked_missing_only_by_a_complete_scan(library, store):
    save(store)
    library.items[ADMIN_MOVIES] = [library.items[ADMIN_MOVIES][0]]  # drop m2 for admin
    library.items[FAMILY_MOVIES] = [library.items[FAMILY_MOVIES][0]]  # and for family

    library.item_failures[ADMIN_4K] = 500  # partial scan: cannot judge
    partial = save(store)
    assert partial.status is ScanStatus.PARTIAL
    assert movie(store, "m2").missing_since is None

    del library.item_failures[ADMIN_4K]
    complete = save(store)
    assert complete.movies_marked_missing == 1
    assert movie(store, "m2").missing_since is not None
    assert store.counts()["movies"] == 3  # never deleted


def test_returning_movie_clears_missing_since(library, store):
    save(store)
    saved = library.items[ADMIN_MOVIES].pop(1)
    library.items[FAMILY_MOVIES].pop(1)
    save(store)
    assert movie(store, "m2").missing_since is not None
    library.items[ADMIN_MOVIES].append(saved)
    save(store)
    assert movie(store, "m2").missing_since is None


def test_movie_in_two_libraries_has_one_row_and_two_links(library, store):
    library.items[ADMIN_4K].append(movie_item("m1"))
    save(store)
    m1 = movie(store, "m1")
    with store.session() as s:
        links = s.scalars(select(MovieLibrary).where(MovieLibrary.movie_id == m1.id)).all()
    assert len(links) == 2
    assert store.counts()["movies"] == 3


def test_media_source_changes_are_mirrored(library, store):
    save(store)
    library.items[ADMIN_MOVIES][0]["MediaSources"][0]["Size"] = 1
    save(store)
    with store.session() as s:
        m1 = s.scalar(select(Movie).where(Movie.jellyfin_item_id == "m1"))
        assert [ms.size_bytes for ms in m1.media_sources] == [1]


def test_vanished_user_is_marked_missing_not_deleted(library, store):
    save(store)
    library.users = [u for u in library.users if u["Id"] != "u-kids"]
    save(store)
    with store.session() as s:
        kids = s.scalar(select(User).where(User.jellyfin_id == "u-kids"))
    assert kids is not None and kids.missing_since is not None


# -- scan run lifecycle ----------------------------------------------------------------


def test_running_scan_is_marked_interrupted_on_next_startup(tmp_path):
    first = Store(tmp_path / "test.db")
    scan_id = first.start_scan()
    assert first.latest_scan().status == ScanStatus.RUNNING

    second = Store(tmp_path / "test.db")  # a new process
    assert second.mark_interrupted() == 1
    with second.session() as s:
        run = s.get(ScanRun, scan_id)
    assert run.status == ScanStatus.INTERRUPTED and run.finished_at is not None


def test_fail_scan_records_the_error(store):
    scan_id = store.start_scan()
    store.fail_scan(scan_id, "boom")
    run = store.latest_scan()
    assert run.status == ScanStatus.FAILED and run.error == "boom"


def test_save_requires_a_started_scan(library, store):
    with pytest.raises(ValueError, match="start_scan"):
        store.save_snapshot(snapshot(), 999)
