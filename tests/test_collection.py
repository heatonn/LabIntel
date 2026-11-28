"""Decision 0017: the Leaving Soon collection in Jellyfin, the toolkit's only Jellyfin write."""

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
from jft.db.schema import JellyfinCollectionAction, Movie
from jft.db.store import Store
from jft.facts import load_facts
from jft.http import ReadOnlyViolation
from jft.jellyfin.client import JellyfinClient
from jft.jellyfin.collection import (
    apply_plan,
    describe,
    desired_items,
    plan_collection,
    undecided_items,
    warning_policy,
)
from jft.rules import Category, evaluate_all
from jft.scan import fetch_snapshot
from jft.season_facts import load_season_facts
from jft.season_rules import evaluate_seasons
from jft.shows import fetch_shows
from jft.sonarr.client import SonarrClient
from jft.sonarr.fetch import fetch_sonarr

runner = CliRunner()
LIBS = ["Movies", "Shows"]
NAME = "Leaving Soon"


def client(writable=True) -> JellyfinClient:
    return JellyfinClient(BASE_URL, API_KEY, writable_collection=NAME if writable else None)


# -- the allowlist ---------------------------------------------------------------------------


def test_readonly_client_refuses_collection_writes(fake_jellyfin):
    with client(writable=False) as c, pytest.raises(ReadOnlyViolation):
        c.create_collection(NAME, [])
    assert fake_jellyfin.collection_writes == []


def test_writable_client_may_touch_only_its_own_collection(fake_jellyfin):
    with client() as c:
        with pytest.raises(ReadOnlyViolation):
            c.create_collection("Favourites", [])  # not the configured name
        with pytest.raises(ReadOnlyViolation):
            c.add_to_collection("col-9", ["m1"])  # an id this client never resolved
        for bad in (
            ("DELETE", "/Items/m1"),
            ("POST", "/Items/m1/Refresh"),
            ("DELETE", "/Collections/col-1"),
        ):
            with pytest.raises(ReadOnlyViolation):
                c.http.request(*bad)
        with pytest.raises(ReadOnlyViolation):
            c.http.post("/Collections", params={"name": NAME}, json={"x": 1})  # a body: refused
        cid = c.create_collection(NAME, ["m1"])
        assert fake_jellyfin.collections[cid] == {"Name": NAME, "Items": ["m1"]}
        c.add_to_collection(cid, ["m2", "s1-s2"])
        c.remove_from_collection(cid, ["m1"])
        assert fake_jellyfin.collections[cid]["Items"] == ["m2", "s1-s2"]
    assert fake_jellyfin.collection_writes == [
        ("POST", "/Collections", {"name": NAME, "isLocked": "false", "ids": "m1"}),
        ("POST", f"/Collections/{cid}/Items", {"ids": "m2,s1-s2"}),
        ("DELETE", f"/Collections/{cid}/Items", {"ids": "m1"}),
    ]


def test_find_collection_learns_the_id_only_for_its_own_name(fake_jellyfin):
    fake_jellyfin.collections["col-7"] = {"Name": NAME, "Items": ["m1"]}
    fake_jellyfin.collections["col-8"] = {"Name": "Leaving Soon (old)", "Items": []}
    with client() as c:
        assert c.find_collection("Nope") is None
        assert c.find_collection(NAME) == "col-7"  # exact name, not the prefix match
        admin = c.admin_user_id()
        assert admin == "u-admin"
        assert [i.id for i in c.collection_items("col-7", admin)] == ["m1"]
        c.add_to_collection("col-7", ["m2"])  # allowed now
        assert c.find_collection("Leaving Soon (old)") == "col-8"
        with pytest.raises(ReadOnlyViolation):
            c.add_to_collection("col-8", ["m2"])  # found, but not the writable name


def test_warning_policy_shortens_every_window_but_never_below_a_month():
    p = Policy(
        policy_version=1, inactivity_months=4, uhd_inactivity_months=3, unwatched_grace_months=2
    )
    w = warning_policy(p)
    assert (w.inactivity_months, w.uhd_inactivity_months, w.unwatched_grace_months) == (3, 2, 1)
    assert w.max_evidence_age_hours == p.max_evidence_age_hours  # everything else untouched
    big = warning_policy(p.model_copy(update={"leaving_soon_warning_months": 6}))
    assert (big.inactivity_months, big.unwatched_grace_months) == (1, 1)
    off = warning_policy(p.model_copy(update={"leaving_soon_warning_months": 0}))
    assert off.model_dump() == {**p.model_dump(), "leaving_soon_warning_months": 0}


# -- the plan ----------------------------------------------------------------------------------


@pytest.fixture
def world(fake_jellyfin, fake_sonarr, tmp_path):
    """m1 watched long ago, m2 never played, m3 in 4K: m2 and m3 are candidates; one show
    nobody watches: both seasons are candidates."""
    seed_library(fake_jellyfin)
    fake_jellyfin.items[("u-family", "lib-movies")][1]["UserData"]["PlaybackPositionTicks"] = 0
    seed_show(fake_jellyfin)
    fake_sonarr.series = [sonarr_series(7, 1, seasons={1: 3, 2: 3})]
    fake_sonarr.files[7] = [
        sonarr_file(100 + s * 10 + e, 7, s, e) for s in (1, 2) for e in (1, 2, 3)
    ]
    store = Store(tmp_path / "test.db")
    scan_id = store.start_scan()
    with JellyfinClient(BASE_URL, API_KEY) as c:
        store.save_snapshot(fetch_snapshot(c, libraries=LIBS), scan_id)
        store.save_shows(fetch_shows(c, libraries=LIBS), scan_id)
    with SonarrClient(SONARR_URL, SONARR_KEY) as c:
        store.save_sonarr(fetch_sonarr(c), scan_id)
    with store.session() as s:
        for m in s.scalars(select(Movie)).all():
            m.first_seen_at = datetime(2020, 1, 1, tzinfo=UTC)
        s.commit()
    return store


def findings_for(store):
    policy = Policy(policy_version=1)
    now = datetime.now(UTC)
    ctx, facts = load_facts(store, policy, now)
    sctx, sfacts = load_season_facts(store, policy, now)
    return evaluate_all(facts, ctx, policy), evaluate_seasons(sfacts, sctx, policy)


def test_desired_items_skip_transcoded_series_like_marking_does(world):
    movies, seasons = findings_for(world)
    frozen = [f.model_copy(update={"sonarr_tags": ["1-noah", "transcoded"]}) for f in seasons]
    wanted = desired_items(movies, frozen, Policy(policy_version=1))
    assert set(wanted) == {"m2"}
    pending = [f.model_copy(update={"sonarr_tags": ["needtranscode"]}) for f in seasons]
    assert set(desired_items([], pending, Policy(policy_version=1))) == set()


def test_desired_items_are_the_candidates_of_both_rule_sets(world):
    movies, seasons = findings_for(world)
    wanted = desired_items(movies, seasons, Policy(policy_version=1))
    # m3 lives in the 4K library, which this world does not scan. Both seasons of the show
    # are leaving, so the show goes in as one series item.
    assert {r.item_id: r.kind for r in wanted.values()} == {"m2": "movie", "s1": "series"}
    assert wanted["s1"].title == "Show s1 (2015)" and wanted["m2"].title.startswith("Movie m2")


def test_partly_leaving_show_contributes_its_seasons(world):
    movies, seasons = findings_for(world)
    kept = [
        f.model_copy(update={"category": Category.PROTECTED, "reasons": ["watching"]})
        if f.season_number == 1
        else f
        for f in seasons
    ]
    wanted = desired_items(movies, kept, Policy(policy_version=1))
    assert {r.item_id: r.kind for r in wanted.values()} == {"m2": "movie", "s1-s2": "season"}
    # A doubted season does not stop the roll-up: judged seasons are the ones that count.
    doubted = [
        f.model_copy(update={"category": Category.INSUFFICIENT_DATA, "reasons": ["no_files"]})
        if f.season_number == 1
        else f
        for f in seasons
    ]
    wanted = desired_items(movies, doubted, Policy(policy_version=1))
    assert {r.item_id: r.kind for r in wanted.values()} == {"m2": "movie", "s1": "series"}


def test_plan_adds_removes_and_keeps(world):
    movies, seasons = findings_for(world)
    wanted = desired_items(movies, seasons, Policy(policy_version=1))
    plan = plan_collection(
        name=NAME, collection_id="col-1", current={"m2": "Movie m2", "m9": "Gone"}, desired=wanted
    )
    assert [r.item_id for r in plan.adds] == ["s1"]
    assert [r.item_id for r in plan.removes] == ["m9"] and plan.unchanged == 1
    assert plan.changes == 2 and not plan.empty
    text = "\n".join(describe(plan))
    assert "Add 1 item(s)" in text and "- Gone" in text and "1 item(s) already" in text
    fresh = plan_collection(name=NAME, collection_id=None, current={}, desired=wanted)
    assert fresh.changes == 3 and "Create the collection" in describe(fresh)[0]
    same = plan_collection(
        name=NAME, collection_id="col-1", current={k: "" for k in wanted}, desired=wanted
    )
    assert same.empty and "Nothing to do" in describe(same)[-1]


def test_apply_creates_then_reconciles_and_journals(world, fake_jellyfin):
    movies, seasons = findings_for(world)
    wanted = desired_items(movies, seasons, Policy(policy_version=1))
    with client() as c:
        plan = plan_collection(name=NAME, collection_id=None, current={}, desired=wanted)
        result = apply_plan(plan, c, world, scan_id=1)
        assert result.created and result.added == 2 and result.failed == 0
        cid = c.find_collection(NAME)
        assert sorted(fake_jellyfin.collections[cid]["Items"]) == ["m2", "s1"]
        # Someone watches m2: it leaves the collection on the next run.
        current = {i.id: i.name for i in c.collection_items(cid, c.admin_user_id())}
        later = {k: v for k, v in wanted.items() if k != "m2"}
        plan2 = plan_collection(name=NAME, collection_id=cid, current=current, desired=later)
        assert [r.item_id for r in plan2.removes] == ["m2"] and plan2.adds == []
        result2 = apply_plan(plan2, c, world, scan_id=1)
        assert result2.removed == 1 and "m2" not in fake_jellyfin.collections[cid]["Items"]
    with world.session() as s:
        rows = s.scalars(
            select(JellyfinCollectionAction).order_by(JellyfinCollectionAction.id)
        ).all()
    assert [(a.action, a.kind) for a in rows] == [
        ("create", "collection"),
        ("add", "movie"),
        ("add", "series"),
        ("remove", "item"),
    ]
    assert all(a.ok and a.collection_name == NAME for a in rows)


# -- CLI -----------------------------------------------------------------------------------------


@pytest.fixture
def cli_world(fake_jellyfin, fake_sonarr, sonarr_env, tmp_path):
    seed_library(fake_jellyfin)
    fake_jellyfin.items[("u-family", "lib-movies")][1]["UserData"]["PlaybackPositionTicks"] = 0
    seed_show(fake_jellyfin)
    fake_sonarr.series = [sonarr_series(7, 1, seasons={1: 3, 2: 3})]
    fake_sonarr.files[7] = [
        sonarr_file(100 + s * 10 + e, 7, s, e) for s in (1, 2) for e in (1, 2, 3)
    ]
    (tmp_path / "policy.yaml").write_text(
        "policy_version: 1\nlibraries: [Movies, Shows]\nunwatched_grace_months: 1\n",
        encoding="utf-8",
    )
    db = tmp_path / "test.db"
    assert runner.invoke(app, ["scan", "--db", str(db)]).exit_code == 0
    with Store(db).session() as s:  # movies first seen "now" would sit in the grace period
        for m in s.scalars(select(Movie)).all():
            m.first_seen_at = datetime(2020, 1, 1, tzinfo=UTC)
        s.commit()
    return db


def test_collection_dry_run_then_apply_then_log(cli_world, fake_jellyfin):
    dry = runner.invoke(app, ["collection", "--dry-run", "--db", str(cli_world)])
    assert dry.exit_code == 0, dry.output
    assert "Create the collection 'Leaving Soon'" in dry.output and "Dry run" in dry.output
    assert fake_jellyfin.collection_writes == []
    refused = runner.invoke(app, ["collection", "--db", str(cli_world)], input="n\n")
    assert refused.exit_code == 1 and "in Jellyfin?" in refused.output
    assert fake_jellyfin.collection_writes == []
    applied = runner.invoke(app, ["collection", "--db", str(cli_world)], input="y\n")
    assert applied.exit_code == 0, applied.output
    assert "'Leaving Soon' created, 2 item(s) added" in applied.output
    assert len(fake_jellyfin.collections) == 1
    again = runner.invoke(app, ["collection", "--db", str(cli_world)])
    assert again.exit_code == 0 and "Nothing to do" in again.output
    log = runner.invoke(app, ["collection", "--log", "--db", str(cli_world)])
    assert "create" in log.output and "[series] Show s1 (2015)" in log.output


def test_collection_warns_a_month_before_the_marks(cli_world, fake_jellyfin, tmp_path):
    """m2 was last played five months ago: still inside the 6-month window for the marks,
    but inside the collection's 5-month warning band."""
    from datetime import timedelta

    from dateutil.relativedelta import relativedelta

    five_months = datetime.now(UTC) - relativedelta(months=5) - timedelta(days=2)
    for lib in (("u-admin", "lib-movies"), ("u-family", "lib-movies")):
        for item in fake_jellyfin.items[lib]:
            if item["Id"] == "m2":
                item["UserData"].update(
                    Played=True,
                    PlayCount=1,
                    LastPlayedDate=five_months.strftime("%Y-%m-%dT%H:%M:%S.0000000Z"),
                )
    assert runner.invoke(app, ["scan", "--db", str(cli_world)]).exit_code == 0
    with Store(cli_world).session() as s:
        for m in s.scalars(select(Movie)).all():
            m.first_seen_at = datetime(2020, 1, 1, tzinfo=UTC)
        s.commit()
    report = runner.invoke(app, ["report", "--db", str(cli_world), "--format", "json"])
    rows = {r["jellyfin_item_id"]: r for r in json.loads(report.stdout)["findings"]}
    assert rows["m2"]["category"] == "protected" and rows["m2"]["reasons"] == "recent_activity"
    dry = runner.invoke(app, ["collection", "--dry-run", "--db", str(cli_world)])
    assert dry.exit_code == 0, dry.output
    assert "Judged 1 month(s) ahead of the marks (5-month window" in dry.output
    assert "+ [movie] Movie m2" in dry.output
    (tmp_path / "policy.yaml").write_text(
        "policy_version: 1\nlibraries: [Movies, Shows]\nunwatched_grace_months: 1\n"
        "leaving_soon_warning_months: 0\n",
        encoding="utf-8",
    )
    exact = runner.invoke(app, ["collection", "--dry-run", "--db", str(cli_world)])
    assert "+ [movie] Movie m2" not in exact.output and "Judged" not in exact.output


def test_undecided_items_stay_in_the_collection(world):
    movies, seasons = findings_for(world)
    doubted_movies = [
        f.model_copy(
            update={"category": Category.INSUFFICIENT_DATA, "reasons": ["coverage_failed"]}
        )
        for f in movies
    ]
    doubted_seasons = [
        f.model_copy(
            update={"category": Category.INSUFFICIENT_DATA, "reasons": ["coverage_failed"]}
        )
        for f in seasons
    ]
    policy = Policy(policy_version=1)
    assert desired_items(doubted_movies, doubted_seasons, policy) == {}
    undecided = undecided_items(doubted_movies, doubted_seasons)
    assert {"m2", "s1", "s1-s1", "s1-s2"} <= undecided
    current = {"m2": "Movie m2", "s1": "Show s1", "m9": "Gone from the library"}
    plan = plan_collection(
        name=NAME, collection_id="col-1", current=current, desired={}, undecided=undecided
    )
    assert plan.held == 2 and [r.item_id for r in plan.removes] == ["m9"]
    assert "2 item(s) in the collection are undecided" in "\n".join(describe(plan))
    # A judged, protected show is not undecided: it does come out.
    assert "s1" not in undecided_items(movies, seasons)


def test_collection_refuses_a_partial_scan(cli_world, fake_jellyfin):
    assert runner.invoke(app, ["collection", "--yes", "--db", str(cli_world)]).exit_code == 0
    before = {k: list(v["Items"]) for k, v in fake_jellyfin.collections.items()}
    writes = len(fake_jellyfin.collection_writes)
    fake_jellyfin.item_failures[("u-family", "lib-tv")] = 500  # a coverage gap
    assert runner.invoke(app, ["scan", "--db", str(cli_world)]).exit_code == 0
    refused = runner.invoke(app, ["collection", "--yes", "--db", str(cli_world)])
    assert refused.exit_code == 1 and "shows scan (#2) is partial" in refused.output
    assert "--allow-partial" in refused.output
    dry = runner.invoke(app, ["collection", "--dry-run", "--db", str(cli_world)])
    assert dry.exit_code == 0 and "Warning: The latest shows scan" in dry.output
    assert "undecided (insufficient data) and stay" in dry.output
    forced = runner.invoke(app, ["collection", "--yes", "--allow-partial", "--db", str(cli_world)])
    assert forced.exit_code == 0, forced.output
    after = {k: list(v["Items"]) for k, v in fake_jellyfin.collections.items()}
    assert "s1" in next(iter(after.values()))  # the doubted show was not taken out
    assert len(fake_jellyfin.collection_writes) >= writes and set(before) == set(after)


def test_collection_disabled_by_policy(cli_world, tmp_path):
    (tmp_path / "policy.yaml").write_text(
        "policy_version: 1\nlibraries: [Movies, Shows]\njellyfin_leaving_soon_collection: null\n",
        encoding="utf-8",
    )
    result = runner.invoke(app, ["collection", "--db", str(cli_world)])
    assert result.exit_code == 2 and "null in the policy" in result.output
