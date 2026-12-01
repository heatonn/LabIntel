"""Decision 0019: anything on the watchlist of a user the policy names is never a candidate."""

import json
from datetime import UTC, datetime

import pytest
from sqlalchemy import select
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
from jft.db.schema import Movie, WatchlistItem
from jft.db.store import Store
from jft.facts import load_facts
from jft.jellyfin.client import JellyfinClient
from jft.rules import Category, evaluate_all
from jft.scan import fetch_snapshot
from jft.season_facts import load_season_facts
from jft.season_rules import evaluate_seasons
from jft.shows import fetch_shows
from jft.sonarr.client import SonarrClient
from jft.sonarr.fetch import fetch_sonarr
from jft.watchlist import fetch_watchlists

runner = CliRunner()
LIBS = ["Movies", "Shows"]


def like(fake, user: str, lib: str, item_id: str) -> None:
    next(i for i in fake.items[(user, lib)] if i["Id"] == item_id)["UserData"]["Likes"] = True


def seed(fake_jellyfin, fake_sonarr):
    """m1 and m2 in Movies, one two-season show; nothing watched recently by anyone."""
    seed_library(fake_jellyfin)
    fake_jellyfin.items[("u-family", "lib-movies")][1]["UserData"]["PlaybackPositionTicks"] = 0
    fake_jellyfin.items[("u-family", "lib-movies")][0]["UserData"]["IsFavorite"] = False
    seed_show(fake_jellyfin)
    fake_sonarr.series = [sonarr_series(7, 1, seasons={1: 3, 2: 3})]
    fake_sonarr.files[7] = [
        sonarr_file(100 + s * 10 + e, 7, s, e) for s in (1, 2) for e in (1, 2, 3)
    ]


def scanned(store: Store) -> int:
    scan_id = store.start_scan()
    with JellyfinClient(BASE_URL, API_KEY) as c:
        snapshot = fetch_snapshot(c, libraries=LIBS)
        store.save_snapshot(snapshot, scan_id)
        store.save_shows(fetch_shows(c, libraries=LIBS), scan_id)
        store.save_watchlists(fetch_watchlists(c, snapshot.users), scan_id)
    with SonarrClient(SONARR_URL, SONARR_KEY) as c:
        store.save_sonarr(fetch_sonarr(c), scan_id)
    with store.session() as s:
        for m in s.scalars(select(Movie)).all():
            m.first_seen_at = datetime(2020, 1, 1, tzinfo=UTC)
        s.commit()
    return scan_id


def findings(store, **policy):
    p = Policy(policy_version=1, **policy)
    now = datetime.now(UTC)
    ctx, facts = load_facts(store, p, now)
    sctx, sfacts = load_season_facts(store, p, now)
    movies = {f.jellyfin_item_id: f for f in evaluate_all(facts, ctx, p)}
    seasons = {f.season_number: f for f in evaluate_seasons(sfacts, sctx, p)}
    return movies, seasons


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "test.db")


def test_fetch_reads_every_users_liked_items(fake_jellyfin, fake_sonarr):
    seed(fake_jellyfin, fake_sonarr)
    like(fake_jellyfin, "u-family", "lib-movies", "m2")
    like(fake_jellyfin, "u-family", "lib-tv", "s1")
    like(fake_jellyfin, "u-admin", "lib-movies", "m1")
    lines: list[str] = []
    with JellyfinClient(BASE_URL, API_KEY) as c:
        users = fetch_snapshot(c, libraries=LIBS).users
        snap = fetch_watchlists(c, users, lines.append)
        got = {(r.user_id, r.item_id, r.item_type) for r in snap.items}
        assert got == {
            ("u-family", "m2", "Movie"),
            ("u-family", "s1", "Series"),
            ("u-admin", "m1", "Movie"),
        }
        assert snap.failed_users == [] and "3 items across 2 of" in lines[-1]
        # One user's request fails: they are listed, the others are still read.
        fake_jellyfin.watchlist_failures["u-admin"] = 500
        lines.clear()
        snap = fetch_watchlists(c, users, lines.append)
    assert snap.failed_users == ["u-admin"] and "u-admin" not in snap.fetched_users
    assert {r.user_id for r in snap.items} == {"u-family"}
    assert any("FAILED" in line for line in lines) and "; 1 failed" in lines[-1]


def test_a_named_users_watchlist_protects_movies_and_whole_shows(store, fake_jellyfin, fake_sonarr):
    seed(fake_jellyfin, fake_sonarr)
    like(fake_jellyfin, "u-family", "lib-movies", "m2")
    like(fake_jellyfin, "u-family", "lib-tv", "s1")  # the series
    scanned(store)
    movies, seasons = findings(store)  # nobody named: the watchlist changes nothing
    assert movies["m2"].category is Category.NEVER_PLAYED
    assert seasons[1].category is Category.NEVER_PLAYED
    movies, seasons = findings(store, protect_watchlist_users=["Family-User"])  # any case
    assert movies["m2"].category is Category.PROTECTED and movies["m2"].reasons == ["watchlist"]
    assert "watchlist of 1 user(s)" in movies["m2"].explanation
    assert "family" not in movies["m2"].explanation.lower()  # no username in the sentence
    assert {seasons[1].reasons[0], seasons[2].reasons[0]} == {"watchlist"}
    # Someone else's watchlist does not count.
    movies, _ = findings(store, protect_watchlist_users=["admin-user"])
    assert movies["m2"].category is Category.NEVER_PLAYED
    by_id, _ = findings(store, protect_watchlist_users=["u-family"])  # a user id works too
    assert by_id["m2"].reasons == ["watchlist"]


def test_a_watchlisted_season_or_episode_protects_that_season_only(
    store, fake_jellyfin, fake_sonarr
):
    seed(fake_jellyfin, fake_sonarr)
    like(fake_jellyfin, "u-family", "lib-tv", "s1-s2e1")  # one episode of season 2
    scanned(store)
    _, seasons = findings(store, protect_watchlist_users=["family-user"])
    assert seasons[2].reasons == ["watchlist"] and seasons[1].category is Category.NEVER_PLAYED


def test_a_failed_watchlist_request_keeps_the_previous_list(store, fake_jellyfin, fake_sonarr):
    seed(fake_jellyfin, fake_sonarr)
    like(fake_jellyfin, "u-family", "lib-movies", "m2")
    scanned(store)
    fake_jellyfin.watchlist_failures["u-family"] = 500
    scanned(store)
    with store.session() as s:
        rows = s.scalars(select(WatchlistItem)).all()
        assert [(r.jellyfin_item_id, r.scan_id) for r in rows] == [("m2", 1)]
    movies, _ = findings(store, protect_watchlist_users=["family-user"])
    assert movies["m2"].reasons == ["watchlist"]
    # Taken off the list and fetched again: the protection goes.
    del fake_jellyfin.watchlist_failures["u-family"]
    fake_jellyfin.items[("u-family", "lib-movies")][1]["UserData"]["Likes"] = False
    scanned(store)
    movies, _ = findings(store, protect_watchlist_users=["family-user"])
    assert movies["m2"].category is Category.NEVER_PLAYED and store.counts()["watchlist_items"] == 0


def test_doubt_and_keep_still_come_first(store, fake_jellyfin, fake_sonarr):
    seed(fake_jellyfin, fake_sonarr)
    like(fake_jellyfin, "u-family", "lib-movies", "m2")
    scanned(store)
    store.add_exclusion("m2", "keep", "mine")
    movies, _ = findings(store, protect_watchlist_users=["family-user"])
    assert movies["m2"].reasons == ["keep"]


def test_scan_and_report_cli(fake_jellyfin, fake_sonarr, sonarr_env, tmp_path):
    seed(fake_jellyfin, fake_sonarr)
    like(fake_jellyfin, "u-family", "lib-movies", "m2")
    (tmp_path / "policy.yaml").write_text(
        "policy_version: 1\nlibraries: [Movies, Shows]\nunwatched_grace_months: 1\n"
        "protect_watchlist_users: [family-user, nobody-here]\n",
        encoding="utf-8",
    )
    db = tmp_path / "test.db"
    result = runner.invoke(app, ["scan", "--db", str(db)])
    assert result.exit_code == 0, result.output
    assert "Watchlist: protecting family-user 1 item(s)" in result.output
    assert "names no Jellyfin user: nobody-here" in result.output
    with Store(db).session() as s:
        for m in s.scalars(select(Movie)).all():
            m.first_seen_at = datetime(2020, 1, 1, tzinfo=UTC)
        s.commit()
    report = runner.invoke(app, ["report", "--db", str(db), "--format", "json"])
    rows = {r["jellyfin_item_id"]: r for r in json.loads(report.stdout)["findings"]}
    assert rows["m2"]["category"] == "protected" and rows["m2"]["reasons"] == "watchlist"
