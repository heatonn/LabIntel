"""V0.2 M2: the Jellyfin shows scan, its storage, and Sonarr matching."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select
from typer.testing import CliRunner

from conftest import (
    API_KEY,
    BASE_URL,
    SONARR_KEY,
    SONARR_URL,
    seed_library,
    seed_show,
    sonarr_series,
)
from jft.cli import app
from jft.db.schema import Episode, Series, SonarrSeries, UserEpisodeState, UserSeriesState
from jft.db.store import Store
from jft.jellyfin.client import JellyfinClient
from jft.scan import CoverageStatus
from jft.shows import fetch_shows
from jft.sonarr.client import SonarrClient
from jft.sonarr.fetch import fetch_sonarr

runner = CliRunner()
LIBS = ["Movies", "Shows"]


def shows(**kwargs):
    with JellyfinClient(BASE_URL, API_KEY) as c:
        return fetch_shows(c, libraries=LIBS, **kwargs)


def cov(snap, user, lib="lib-tv"):
    return next(c for c in snap.coverage if (c.user_id, c.library_id) == (user, lib))


# -- fetch -------------------------------------------------------------------------------


def test_fetch_series_seasons_episodes_and_states(fake_jellyfin):
    eps = seed_show(fake_jellyfin)
    # admin watched s1 fully, family favourited the show and watched one episode
    for ep in fake_jellyfin.items[("u-admin", "lib-tv")]:
        if ep["Type"] == "Episode" and ep["ParentIndexNumber"] == 1:
            ep["UserData"].update(
                Played=True, PlayCount=1, LastPlayedDate="2026-01-10T20:00:00.0000000Z"
            )
    fam = fake_jellyfin.items[("u-family", "lib-tv")]
    next(i for i in fam if i["Type"] == "Series")["UserData"]["IsFavorite"] = True
    next(i for i in fam if i["Id"] == "s1-s2e1")["UserData"].update(Played=True, PlayCount=1)

    snap = shows()
    assert [lib.jellyfin_id for lib in snap.libraries] == ["lib-tv"]
    assert [s.jellyfin_id for s in snap.series] == ["s1"]
    assert (
        snap.series[0].provider_ids["Tvdb"] == "300001"
        and snap.series[0].path == "/media/tv/Show s1"
    )
    assert sorted(s.season_number for s in snap.seasons) == [1, 2]
    assert len(snap.episodes) == 6 and len(eps) == 2
    ep = next(e for e in snap.episodes if e.jellyfin_id == "s1-s2e3")
    assert (ep.season_number, ep.episode_number) == (2, 3)
    assert ep.premiere_date == datetime(2016, 10, 3, tzinfo=UTC)
    assert cov(snap, "u-admin").status is CoverageStatus.OK
    assert cov(snap, "u-kids").status is CoverageStatus.NO_ACCESS
    assert snap.complete

    states = {(s.user_id, s.episode_jellyfin_id): s for s in snap.episode_states}
    assert len(states) == 12  # 6 episodes x 2 users with access
    assert (
        states[("u-admin", "s1-s1e2")].played
        and states[("u-admin", "s1-s1e2")].last_played_at.year == 2026
    )
    assert not states[("u-family", "s1-s1e2")].played
    assert states[("u-family", "s1-s2e1")].play_count == 1
    fav = {(s.user_id, s.series_jellyfin_id): s.is_favorite for s in snap.series_states}
    assert fav == {("u-admin", "s1"): False, ("u-family", "s1"): True}


def test_details_once_then_light_requests(fake_jellyfin):
    seed_show(fake_jellyfin)
    shows()
    reqs = [
        (p["userId"], p["includeItemTypes"], "fields" in p) for p in fake_jellyfin.item_requests()
    ]
    assert ("u-admin", "Series", True) in reqs and ("u-admin", "Episode", True) in reqs
    assert ("u-admin", "Season", False) in reqs  # seasons once, no fields needed
    assert ("u-family", "Episode", False) in reqs and ("u-family", "Series", False) in reqs
    assert ("u-family", "Season", False) not in reqs  # seasons are not per-user


def test_failed_user_is_a_gap(fake_jellyfin):
    seed_show(fake_jellyfin)
    fake_jellyfin.item_failures[("u-family", "lib-tv")] = 500
    snap = shows()
    assert cov(snap, "u-family").status is CoverageStatus.FAILED and not snap.complete
    assert {s.user_id for s in snap.episode_states} == {"u-admin"}


def test_episode_hidden_from_details_user_is_backfilled(fake_jellyfin):
    seed_show(fake_jellyfin, user_ids=("u-admin",))
    seed_show(fake_jellyfin, user_ids=("u-family",), seasons=(1, 2, 3))  # family sees s3 too
    snap = shows()
    assert "s1-s3e1" in {e.jellyfin_id for e in snap.episodes}
    backfills = [p for p in fake_jellyfin.item_requests() if "ids" in p]
    assert backfills and backfills[0]["includeItemTypes"] == "Episode"


def test_no_show_libraries_selected_gives_empty_snapshot(fake_jellyfin):
    seed_show(fake_jellyfin)
    with JellyfinClient(BASE_URL, API_KEY) as c:
        snap = fetch_shows(c, libraries=["Movies"])
    assert snap.series == [] and snap.coverage == []


# -- store -------------------------------------------------------------------------------


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "test.db")


def saved(store, fake_jellyfin):
    """Save movies (for users/libraries) and shows in one scan."""
    scan_id = store.start_scan()
    with JellyfinClient(BASE_URL, API_KEY) as c:
        from jft.scan import fetch_snapshot

        store.save_snapshot(fetch_snapshot(c, libraries=LIBS), scan_id)
        result = store.save_shows(fetch_shows(c, libraries=LIBS), scan_id)
    return result, scan_id


def test_save_shows_and_idempotence(store, fake_jellyfin):
    seed_library(fake_jellyfin)
    seed_show(fake_jellyfin)
    first, _ = saved(store, fake_jellyfin)
    assert (first.series_new, first.episodes_new, first.episode_states_written) == (1, 6, 12)
    counts = store.counts()
    assert counts["series"] == 1 and counts["seasons"] == 2 and counts["episodes"] == 6
    assert counts["user_episode_states"] == 12 and counts["user_series_states"] == 2
    assert counts["series_libraries"] == 1
    second, _ = saved(store, fake_jellyfin)
    assert (second.series_new, second.series_updated) == (0, 1)
    assert store.counts()["user_episode_states"] == 12
    with store.session() as s:
        assert s.scalar(select(func.max(UserEpisodeState.scan_id))) == 2


def test_failed_user_keeps_old_episode_states(store, fake_jellyfin):
    seed_library(fake_jellyfin)
    seed_show(fake_jellyfin)
    _, scan1 = saved(store, fake_jellyfin)
    fake_jellyfin.item_failures[("u-family", "lib-tv")] = 500
    saved(store, fake_jellyfin)
    with store.session() as s:
        fam = s.scalar(
            select(func.min(UserEpisodeState.scan_id)).where(UserEpisodeState.user_id == 2)
        )
        adm = s.scalar(
            select(func.max(UserEpisodeState.scan_id)).where(UserEpisodeState.user_id == 1)
        )
    assert fam == scan1 and adm == scan1 + 1


def test_state_changes_are_applied(store, fake_jellyfin):
    seed_library(fake_jellyfin)
    seed_show(fake_jellyfin)
    saved(store, fake_jellyfin)
    ep = next(i for i in fake_jellyfin.items[("u-admin", "lib-tv")] if i["Id"] == "s1-s1e1")
    ep["UserData"].update(Played=True, PlayCount=2, LastPlayedDate="2026-05-01T00:00:00.0000000Z")
    saved(store, fake_jellyfin)
    with store.session() as s:
        row = s.scalar(
            select(UserEpisodeState)
            .join(Episode)
            .where(Episode.jellyfin_id == "s1-s1e1", UserEpisodeState.user_id == 1)
        )
    assert (
        row.played
        and row.play_count == 2
        and row.last_played_at == datetime(2026, 5, 1, tzinfo=UTC)
    )


def test_missing_series_marked_by_complete_scan_only(store, fake_jellyfin):
    seed_library(fake_jellyfin)
    seed_show(fake_jellyfin, n=1)
    seed_show(fake_jellyfin, n=2)
    saved(store, fake_jellyfin)
    for key in (("u-admin", "lib-tv"), ("u-family", "lib-tv")):
        fake_jellyfin.items[key] = [
            i for i in fake_jellyfin.items[key] if not i["Id"].startswith("s2")
        ]
    fake_jellyfin.item_failures[("u-family", "lib-tv")] = 500
    saved(store, fake_jellyfin)
    with store.session() as s:
        assert s.scalar(select(Series).where(Series.jellyfin_id == "s2")).missing_since is None
    del fake_jellyfin.item_failures[("u-family", "lib-tv")]
    saved(store, fake_jellyfin)
    with store.session() as s:
        assert s.scalar(select(Series).where(Series.jellyfin_id == "s2")).missing_since is not None
        assert (
            s.scalar(select(Episode).where(Episode.jellyfin_id == "s2-s1e1")).missing_since
            is not None
        )
    assert store.counts()["series"] == 2


def test_sonarr_series_match_by_tvdb_imdb_then_folder(store, fake_jellyfin, fake_sonarr):
    seed_library(fake_jellyfin)
    seed_show(fake_jellyfin, n=1)
    seed_show(fake_jellyfin, n=2)
    seed_show(fake_jellyfin, n=3)
    fake_sonarr.series = [
        sonarr_series(7, 1),  # tvdb match
        sonarr_series(8, 2, tvdbId=999, imdbId="tt0300002"),  # imdb fallback
        sonarr_series(9, 3, tvdbId=998, imdbId="tt0999999", path="/data/tv/Show s3"),  # folder
        sonarr_series(10, 42),  # nothing in Jellyfin
    ]
    scan_id = store.start_scan()
    store.save_sonarr(fetch_sonarr(SonarrClient(SONARR_URL, SONARR_KEY)), scan_id)
    result, _ = saved(store, fake_jellyfin)
    assert result.matched_sonarr == 3
    with store.session() as s:
        rows = {
            r.sonarr_id: (r.matched_by, r.series_id is not None)
            for r in s.scalars(select(SonarrSeries)).all()
        }
    assert rows == {7: ("tvdb", True), 8: ("imdb", True), 9: ("folder", True), 10: (None, False)}


def test_series_states_record_favorites(store, fake_jellyfin):
    seed_library(fake_jellyfin)
    seed_show(fake_jellyfin)
    fam = fake_jellyfin.items[("u-family", "lib-tv")]
    next(i for i in fam if i["Type"] == "Series")["UserData"]["IsFavorite"] = True
    saved(store, fake_jellyfin)
    with store.session() as s:
        favs = {st.user_id: st.is_favorite for st in s.scalars(select(UserSeriesState)).all()}
    assert favs == {1: False, 2: True}


# -- command -----------------------------------------------------------------------------


def test_scan_command_saves_shows_when_a_tv_library_is_selected(
    fake_jellyfin, jellyfin_env, tmp_path
):
    seed_library(fake_jellyfin)
    seed_show(fake_jellyfin)
    (tmp_path / "policy.yaml").write_text(
        "policy_version: 1\nlibraries: [Movies, Shows]\n", encoding="utf-8"
    )
    db = tmp_path / "test.db"
    result = runner.invoke(app, ["scan", "--db", str(db)])
    assert result.exit_code == 0, result.output
    assert (
        "Shows:     1 new series, 0 updated, 6 new episodes, 12 episode states written"
        in result.output
    )
    assert "Shows: 2 of 3 users have access" in result.output
    dry = runner.invoke(app, ["scan", "--dry-run", "--db", str(db)])
    assert (
        "Shows:     1 series, 6 episodes, 12 episode states fetched (dry run, not saved)"
        in dry.output
    )


def test_scan_command_skips_shows_without_a_tv_library(fake_jellyfin, jellyfin_env, tmp_path):
    seed_library(fake_jellyfin)
    db = tmp_path / "test.db"
    result = runner.invoke(app, ["scan", "--db", str(db)])
    assert result.exit_code == 0 and "Shows:" not in result.output


def test_bulk_upsert_handles_more_rows_than_one_sqlite_statement_allows(store, fake_jellyfin):
    """The real scan failed at 5,000 rows x 9 columns (SQLite's 32,766-parameter limit)."""
    seed_library(fake_jellyfin)
    seed_show(fake_jellyfin, seasons=tuple(range(1, 21)), episodes=150)  # 3,000 episodes
    result, _ = saved(store, fake_jellyfin)
    assert result.episode_states_written == 6000  # 2 users with access
    assert store.counts()["user_episode_states"] == 6000
    again, _ = saved(store, fake_jellyfin)
    assert again.episode_states_written == 6000 and store.counts()["user_episode_states"] == 6000
