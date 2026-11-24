"""V0.2 M3: season facts out of the database, and `jft report --kind seasons`."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from typer.testing import CliRunner

from conftest import (
    API_KEY,
    BASE_URL,
    SONARR_KEY,
    SONARR_URL,
    seed_library,
    seed_show,
    sonarr_file,
    sonarr_series,
)
from jft.cli import app
from jft.config import Policy
from jft.db.store import Store
from jft.jellyfin.client import JellyfinClient
from jft.scan import fetch_snapshot
from jft.season_facts import load_season_facts
from jft.shows import fetch_shows
from jft.sonarr.client import SonarrClient
from jft.sonarr.fetch import fetch_sonarr

runner = CliRunner()
LIBS = ["Movies", "Shows"]
NOW = datetime.now(UTC).replace(microsecond=0)
RECENT = NOW - timedelta(days=5)  # family's play in S2: inside any window, so "active"


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "test.db")


def world(fake_jellyfin, fake_sonarr, with_sonarr=True):
    """One show (seasons 1 and 2, three episodes each) for admin and family; Sonarr knows
    it as series 7 with a third season of files Jellyfin has not indexed."""
    seed_library(fake_jellyfin)
    seed_show(fake_jellyfin)
    admin = fake_jellyfin.items[("u-admin", "lib-tv")]
    for item in admin:
        if item["Type"] == "Episode" and item["ParentIndexNumber"] == 1:
            item["UserData"].update(
                Played=True, PlayCount=1, LastPlayedDate="2026-01-10T20:00:00.0000000Z"
            )
    family = fake_jellyfin.items[("u-family", "lib-tv")]
    next(i for i in family if i["Type"] == "Series")["UserData"]["IsFavorite"] = True
    next(i for i in family if i["Id"] == "s1-s2e1")["UserData"].update(
        Played=True, PlayCount=1, LastPlayedDate=RECENT.strftime("%Y-%m-%dT%H:%M:%S.0000000Z")
    )
    next(i for i in family if i["Id"] == "s1-s2e2")["UserData"]["PlaybackPositionTicks"] = 9_000
    if with_sonarr:
        fake_sonarr.series = [sonarr_series(7, 1, seasons={1: 3, 2: 3, 3: 3})]
        fake_sonarr.files[7] = [
            sonarr_file(100 + s * 10 + e, 7, s, e) for s in (1, 2, 3) for e in (1, 2, 3)
        ]


def saved(store, with_sonarr=True):
    scan_id = store.start_scan()
    with JellyfinClient(BASE_URL, API_KEY) as c:
        store.save_snapshot(fetch_snapshot(c, libraries=LIBS), scan_id)
        store.save_shows(fetch_shows(c, libraries=LIBS), scan_id)
    if with_sonarr:
        with SonarrClient(SONARR_URL, SONARR_KEY) as c:
            store.save_sonarr(fetch_sonarr(c), scan_id)
    return scan_id


def by_season(facts):
    return {f.season_number: f for f in facts}


def test_facts_fold_episode_states_per_user_and_join_sonarr(store, fake_jellyfin, fake_sonarr):
    world(fake_jellyfin, fake_sonarr)
    saved(store)
    ctx, facts = load_season_facts(store, Policy(policy_version=1), NOW)
    assert ctx.scan_id == 1 and ctx.scan_status == "complete"
    seasons = by_season(facts)
    assert sorted(seasons) == [1, 2, 3]

    s1 = seasons[1]
    assert s1.series_title == "Show s1" and s1.season_jellyfin_id == "s1-s1"
    assert s1.episode_count == 3 and s1.library_names == ["Shows"]
    assert (s1.series_first_season, s1.series_last_season) == (1, 3)  # from Sonarr's list
    admin = next(st for st in s1.states if st.user_name == "admin-user")
    assert (admin.episodes_played, admin.episodes_in_progress, admin.undated_plays) == (3, 0, 0)
    assert admin.last_played_at == datetime(2026, 1, 10, 20, tzinfo=UTC) and not admin.is_favorite
    fam = next(st for st in s1.states if st.user_name == "family-user")
    assert fam.is_favorite and fam.episodes_played == 0  # favourite rides on every season
    assert not admin.is_active and not fam.is_active  # admin's S1 plays are from January
    s2_fam = next(st for st in seasons[2].states if st.user_name == "family-user")
    assert s2_fam.is_active  # one recent play plus a resume position
    assert s1.series_active_seasons == [2] and seasons[3].series_active_seasons == [2]
    assert s1.series_latest_added == datetime(2025, 4, 21, 3, tzinfo=UTC)
    assert (
        s1.sonarr_series
        and s1.sonarr_series.votes == 8200
        and s1.sonarr_series.matched_by == "tvdb"
    )
    assert s1.sonarr_season and s1.sonarr_season.episode_file_count == 3
    assert s1.sonarr_season.size_on_disk == 3 * 2_000_000_000
    assert s1.sonarr_season.earliest_file_added_at == datetime(2025, 4, 21, 3, tzinfo=UTC)
    assert s1.users_checked == sorted(["u-admin", "u-family"]) and s1.users_failed == []

    s2 = seasons[2]
    fam2 = next(st for st in s2.states if st.user_name == "family-user")
    assert (fam2.episodes_played, fam2.episodes_in_progress) == (1, 1)
    assert fam2.last_played_at == RECENT

    s3 = seasons[3]  # Sonarr-only: files on disk, no Jellyfin season item
    assert s3.season_jellyfin_id is None and s3.episode_count == 0
    assert [st.is_favorite for st in s3.states] == [True]  # the favourite rides along; no plays
    assert s3.sonarr_season and s3.sonarr_season.episode_file_count == 3


def test_facts_without_sonarr_use_jellyfin_season_numbers(store, fake_jellyfin, fake_sonarr):
    world(fake_jellyfin, fake_sonarr, with_sonarr=False)
    saved(store, with_sonarr=False)
    _, facts = load_season_facts(store, Policy(policy_version=1), NOW)
    seasons = by_season(facts)
    assert sorted(seasons) == [1, 2]
    assert seasons[1].sonarr_series is None and seasons[1].sonarr_season is None
    assert (seasons[1].series_first_season, seasons[1].series_last_season) == (1, 2)


def test_failed_user_and_user_scope_are_reflected(store, fake_jellyfin, fake_sonarr):
    world(fake_jellyfin, fake_sonarr)
    fake_jellyfin.item_failures[("u-family", "lib-tv")] = 500
    saved(store)
    _, facts = load_season_facts(store, Policy(policy_version=1), NOW)
    s1 = by_season(facts)[1]
    assert s1.users_failed == ["u-family"] and s1.users_checked == ["u-admin"]
    ctx, facts = load_season_facts(store, Policy(policy_version=1, user_scope=["u-admin"]), NOW)
    assert ctx.excluded_users == ["u-family", "u-kids"]
    assert {st.user_id for st in by_season(facts)[1].states} == {"u-admin"}


def test_no_shows_run_means_no_scan(store, fake_jellyfin, fake_sonarr):
    seed_library(fake_jellyfin)
    scan_id = store.start_scan()
    with JellyfinClient(BASE_URL, API_KEY) as c:
        store.save_snapshot(fetch_snapshot(c, libraries=["Movies"]), scan_id)
    ctx, facts = load_season_facts(store, Policy(policy_version=1), NOW)
    assert ctx.scan_id is None and facts == []


# -- CLI -----------------------------------------------------------------------------------------


def scanned(fake_jellyfin, fake_sonarr, tmp_path):
    world(fake_jellyfin, fake_sonarr)
    (tmp_path / "policy.yaml").write_text(
        "policy_version: 1\nlibraries: [Movies, Shows]\n", encoding="utf-8"
    )
    db = tmp_path / "test.db"
    result = runner.invoke(app, ["scan", "--db", str(db)])
    assert result.exit_code == 0, result.output
    assert "1 seasons written" not in result.output  # 4 seasons incl. specials
    assert "matched to Jellyfin" in result.output
    return db


def test_report_kind_seasons_text(fake_jellyfin, fake_sonarr, sonarr_env, tmp_path):
    db = scanned(fake_jellyfin, fake_sonarr, tmp_path)
    result = runner.invoke(
        app, ["report", "--kind", "seasons", "--db", str(db), "--show", "protected"]
    )
    assert result.exit_code == 0, result.output
    assert "Scan:      #1 (complete)" in result.output and "(shows)" in result.output
    assert "3 episodes to count as watched" in result.output
    assert "Category             Seasons       GiB" in result.output
    # Family is actively watching S2 -> protected; S1 is behind the watcher -> candidate;
    # S3 is not in Jellyfin -> doubt.
    assert "protected: 1 seasons" in result.output
    assert "- Show s1 S02 (2015)  [inner" in result.output
    assert "actively watching this season" in result.output
    assert "Tiers: first 1, inner 1, last 1" in result.output
    behind = runner.invoke(
        app, ["report", "--kind", "seasons", "--db", str(db), "--show", "review_cleanup"]
    )
    assert "- Show s1 S01 (2015)  [first" in behind.output
    assert "past this season (on S02)" in behind.output


def test_report_kind_seasons_exports(fake_jellyfin, fake_sonarr, sonarr_env, tmp_path):
    db = scanned(fake_jellyfin, fake_sonarr, tmp_path)
    out = tmp_path / "seasons.csv"
    result = runner.invoke(
        app, ["report", "--kind", "seasons", "--db", str(db), "--format", "csv", "--out", str(out)]
    )
    assert result.exit_code == 0, result.output
    text = out.read_text(encoding="utf-8")
    assert text.splitlines()[0].startswith(
        "kind,series_jellyfin_id,series_title,year,season_number"
    )
    assert text.count("\n") == 4 and "family-user" not in text
    result = runner.invoke(
        app, ["report", "--kind", "seasons", "--db", str(db), "--format", "json"]
    )
    doc = json.loads(result.stdout)
    assert doc["kind"] == "seasons" and doc["season_min_episodes_played"] == 3
    rows = {r["season_number"]: r for r in doc["findings"]}
    assert rows[3]["category"] == "insufficient_data" and "not_in_jellyfin" in rows[3]["reasons"]
    assert rows[1]["size_gib"] == round(3 * 2_000_000_000 / 1024**3, 2)


def test_report_kind_seasons_without_a_shows_scan(fake_jellyfin, jellyfin_env, tmp_path):
    seed_library(fake_jellyfin)
    db = tmp_path / "test.db"
    assert runner.invoke(app, ["scan", "--db", str(db)]).exit_code == 0
    result = runner.invoke(app, ["report", "--kind", "seasons", "--db", str(db)])
    assert result.exit_code == 1 and "No completed shows scan" in result.output
