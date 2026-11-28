"""V0.2 M4: marking seasons in Sonarr (unmonitor + series tag), journalled, confirmed."""

import copy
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
from jft.db.schema import SonarrSeason, SonarrSeasonAction
from jft.db.store import Store
from jft.http import ReadOnlyViolation
from jft.jellyfin.client import JellyfinClient
from jft.rules import Category
from jft.scan import fetch_snapshot
from jft.season_facts import load_season_facts
from jft.season_rules import evaluate_seasons
from jft.shows import fetch_shows
from jft.sonarr.client import SonarrClient, differs_only_in_monitoring_and_tags
from jft.sonarr.fetch import fetch_sonarr
from jft.sonarr.marks import apply_plan, describe, plan_seasons, plan_unmark_seasons

runner = CliRunner()
LIBS = ["Movies", "Shows"]
TAGS = {"deletion"}


def client(writable=True) -> SonarrClient:
    return SonarrClient(SONARR_URL, SONARR_KEY, writable_tags=TAGS if writable else None)


def seed(fake_jellyfin, fake_sonarr):
    """One show, two seasons of three episodes, nobody has watched anything; Sonarr knows it
    as series 7 with files imported in April 2025: both seasons are never_played candidates."""
    seed_library(fake_jellyfin)
    seed_show(fake_jellyfin)
    fake_sonarr.series = [sonarr_series(7, 1, seasons={1: 3, 2: 3})]
    fake_sonarr.files[7] = [
        sonarr_file(100 + s * 10 + e, 7, s, e) for s in (1, 2) for e in (1, 2, 3)
    ]


def saved(store):
    scan_id = store.start_scan()
    with JellyfinClient(BASE_URL, API_KEY) as c:
        store.save_snapshot(fetch_snapshot(c, libraries=LIBS), scan_id)
        store.save_shows(fetch_shows(c, libraries=LIBS), scan_id)
    with SonarrClient(SONARR_URL, SONARR_KEY) as c:
        store.save_sonarr(fetch_sonarr(c), scan_id)
    return scan_id


def findings_for(store, **policy):
    p = Policy(policy_version=1, **policy)
    ctx, facts = load_season_facts(store, p, datetime.now(UTC))
    return p, ctx, evaluate_seasons(facts, ctx, p)


@pytest.fixture
def world(fake_jellyfin, fake_sonarr, tmp_path):
    seed(fake_jellyfin, fake_sonarr)
    store = Store(tmp_path / "test.db")
    saved(store)
    return store


def fresh(c: SonarrClient):
    return c.series_raw(), c.tags()


# -- the allowlist ---------------------------------------------------------------------------


def test_readonly_client_refuses_every_write(fake_sonarr):
    with client(writable=False) as c, pytest.raises(ReadOnlyViolation):
        c.http.post("/api/v3/tag", json={"label": "deletion"})
    assert fake_sonarr.writes == []


def test_body_check_allows_only_monitoring_and_tag_changes():
    original = {
        "id": 7,
        "title": "X",
        "tags": [1],
        "seasons": [{"seasonNumber": 1, "monitored": True}],
    }
    ok = copy.deepcopy(original)
    ok["seasons"][0]["monitored"] = False
    ok["tags"] = [1, 3]
    assert differs_only_in_monitoring_and_tags(original, ok)
    for bad in (
        {**original, "title": "Y"},
        {**original, "seasons": []},
        {**original, "seasons": [{"seasonNumber": 2, "monitored": True}]},
        {**original, "path": "/elsewhere"},
        {k: v for k, v in original.items() if k != "title"},
        {**original, "tags": ["deletion"]},
    ):
        assert not differs_only_in_monitoring_and_tags(original, bad)


def test_put_series_is_allowed_only_for_a_fetched_series_with_writable_tag_changes(fake_sonarr):
    fake_sonarr.series = [sonarr_series(7, 1, seasons={1: 3})]
    with client() as c:
        raw, _ = fresh(c)
        c.tags()
        body = copy.deepcopy(raw[0])
        body["seasons"][1]["monitored"] = False
        c.update_series(body)  # allowed: only a season flag changed
        assert fake_sonarr.season_monitored(7, 1) is False

        body = copy.deepcopy(raw[0])
        body["tags"] = [1]  # 'keep' is not a writable label
        with pytest.raises(ReadOnlyViolation):
            c.update_series(body)
        body = copy.deepcopy(raw[0])
        body["title"] = "renamed"
        with pytest.raises(ReadOnlyViolation):
            c.update_series(body)
        with pytest.raises(ReadOnlyViolation):
            c.update_series({**copy.deepcopy(raw[0]), "id": 99})
        with pytest.raises(ReadOnlyViolation):
            c.http.delete("/api/v3/series/7")
        with pytest.raises(ReadOnlyViolation):
            c.http.post("/api/v3/tag", json={"label": "keep"})
        tag_id = c.ensure_tag("deletion")
        body = copy.deepcopy(c.raw_series(7))
        body["tags"] = sorted(set(body["tags"]) | {tag_id})
        c.update_series(body)
        assert fake_sonarr.tag_labels(7) == ["deletion"]


# -- the plan ----------------------------------------------------------------------------------


def test_plan_unmonitors_candidates_and_tags_the_series(world, fake_sonarr):
    policy, _, findings = findings_for(world)
    assert {f.season_number: f.category for f in findings} == {
        1: Category.NEVER_PLAYED,
        2: Category.NEVER_PLAYED,
    }
    with client() as c:
        raw, names = fresh(c)
        plan = plan_seasons(
            findings=findings,
            fresh=raw,
            tag_names=names,
            policy=policy,
            journal=world.season_journal_state(),
        )
    assert [(r.sonarr_id, r.season_number) for r in plan.unmonitor] == [(7, 1), (7, 2)]
    assert plan.monitor == [] and plan.tag_adds == [(7, "Show s1")] and plan.tag_removes == []
    assert plan.preexisting == [] and plan.changes == 3
    text = "\n".join(describe(plan, findings))
    assert "Unmonitor 2 season(s)" in text and "Show s1 S01" in text and "never_played" in text


def test_preexisting_unmonitored_season_is_journalled_not_touched(world, fake_sonarr):
    fake_sonarr.series[0]["seasons"][2]["monitored"] = False  # owner unmonitored S2 by hand
    policy, _, findings = findings_for(world)
    with client() as c:
        raw, names = fresh(c)
        plan = plan_seasons(
            findings=findings,
            fresh=raw,
            tag_names=names,
            policy=policy,
            journal=world.season_journal_state(),
        )
    assert [r.season_number for r in plan.unmonitor] == [1]
    assert [r.season_number for r in plan.preexisting] == [2]
    assert plan.tag_adds == [(7, "Show s1")]


def test_plan_remonitors_a_marked_season_the_rules_now_protect(world, fake_jellyfin, fake_sonarr):
    fake_sonarr.series[0]["seasons"][1]["monitored"] = False  # S1 marked (by hand or toolkit)
    fake_sonarr.series[0]["tags"] = [1, 3]  # the owner's keep tag now protects every season
    fake_sonarr.tags[3] = "deletion"
    saved(world)
    policy, _, findings = findings_for(world)
    assert {f.reasons[0] for f in findings} == {"sonarr_keep_tag"}
    with client() as c:
        raw, names = fresh(c)
        plan = plan_seasons(
            findings=findings,
            fresh=raw,
            tag_names=names,
            policy=policy,
            journal=world.season_journal_state(),
        )
        assert [r.season_number for r in plan.monitor] == [1] and plan.unmonitor == []
        assert plan.tag_removes == []  # the owner set that tag; only toolkit tags come off
        assert "unmonitored by hand before the toolkit ran" in "\n".join(describe(plan, findings))
        world.add_season_actions(
            [
                SonarrSeasonAction(
                    created_at=datetime.now(UTC),
                    sonarr_id=7,
                    title="Show s1",
                    season_number=None,
                    action="tag_add",
                    tag="deletion",
                    toolkit_version="test",
                    ok=True,
                )
            ]
        )
        ours = plan_seasons(
            findings=findings,
            fresh=raw,
            tag_names=names,
            policy=policy,
            journal=world.season_journal_state(),
        )
        assert ours.tag_removes == [(7, "Show s1")]  # nothing marked once S1 is back
        kept = plan_seasons(
            findings=findings,
            fresh=raw,
            tag_names=names,
            policy=policy,
            journal=world.season_journal_state(),
            remonitor=False,
        )
    assert kept.monitor == [] and kept.tag_removes == [] and kept.empty


def test_transcoded_and_series_unmonitored_are_left_alone(world, fake_sonarr):
    policy, _, findings = findings_for(world)
    fake_sonarr.series[0]["tags"] = [2]  # transcoded
    with client() as c:
        raw, names = fresh(c)
        plan = plan_seasons(
            findings=findings,
            fresh=raw,
            tag_names=names,
            policy=policy,
            journal=world.season_journal_state(),
        )
    assert plan.empty and plan.skipped_transcoded == ["Show s1"]
    fake_sonarr.series[0]["tags"] = []
    fake_sonarr.series[0]["monitored"] = False
    with client() as c:
        raw, names = fresh(c)
        plan = plan_seasons(
            findings=findings,
            fresh=raw,
            tag_names=names,
            policy=policy,
            journal=world.season_journal_state(),
        )
    assert plan.empty and plan.skipped_series_unmonitored == ["Show s1"]


def test_undecided_seasons_are_not_remonitored(world, fake_jellyfin, fake_sonarr):
    fake_sonarr.series[0]["seasons"][1]["monitored"] = False
    fake_jellyfin.item_failures[("u-family", "lib-tv")] = 500  # coverage gap -> doubt
    saved(world)
    policy, _, findings = findings_for(world)
    assert all(f.category is Category.INSUFFICIENT_DATA for f in findings)
    with client() as c:
        raw, names = fresh(c)
        plan = plan_seasons(
            findings=findings,
            fresh=raw,
            tag_names=names,
            policy=policy,
            journal=world.season_journal_state(),
        )
    assert plan.monitor == [] and plan.unmonitor == [] and plan.tag_adds == [(7, "Show s1")]


# -- applying ------------------------------------------------------------------------------------


def apply_world(world, fake_sonarr):
    policy, ctx, findings = findings_for(world)
    with client() as c:
        raw, names = fresh(c)
        plan = plan_seasons(
            findings=findings,
            fresh=raw,
            tag_names=names,
            policy=policy,
            journal=world.season_journal_state(),
        )
        result = apply_plan(plan, c, world, findings, ctx.scan_id)
    return plan, result


def test_apply_puts_the_series_back_with_only_monitoring_and_tags_changed(world, fake_sonarr):
    fake_sonarr.series[0]["seasons"][2]["monitored"] = False  # S2 pre-existing
    before = copy.deepcopy(fake_sonarr.series[0])
    plan, result = apply_world(world, fake_sonarr)
    assert (result.unmonitored, result.tags_added, result.failed) == (1, 1, 0)
    puts = [w for w in fake_sonarr.writes if w[0] == "PUT"]
    assert len(puts) == 1 and puts[0][1] == "/api/v3/series/7"
    assert differs_only_in_monitoring_and_tags(before, puts[0][2])
    assert fake_sonarr.season_monitored(7, 1) is False and fake_sonarr.tag_labels(7) == ["deletion"]
    with world.session() as s:
        rows = s.scalars(select(SonarrSeasonAction).order_by(SonarrSeasonAction.id)).all()
        assert [(a.action, a.season_number, a.ok) for a in rows] == [
            ("unmonitor", 1, True),
            ("tag_add", None, True),
            ("preexisting", 2, True),
        ]
        assert rows[0].category == "never_played" and rows[0].series_id is not None
        mirrored = s.scalar(select(SonarrSeason).where(SonarrSeason.season_number == 1))
        assert mirrored.monitored is False
    state = world.season_journal_state()
    assert state.unmonitored_by_toolkit == {(7, 1)} and state.known == {(7, 1), (7, 2)}
    assert state.tagged_by_toolkit == {7}
    # Idempotent: a second run finds nothing to do and journals nothing new.
    plan2, result2 = apply_world(world, fake_sonarr)
    assert plan2.empty and result2.unmonitored == 0 and world.counts()["sonarr_season_actions"] == 3


def test_failed_put_is_journalled_and_changes_nothing_locally(world, fake_sonarr):
    fake_sonarr.failures["put"] = 500
    plan, result = apply_world(world, fake_sonarr)
    assert result.failed == 3 and result.unmonitored == 0
    with world.session() as s:
        rows = s.scalars(select(SonarrSeasonAction)).all()
        assert all(not a.ok and "500" in a.error for a in rows) and len(rows) == 3
        numbered = s.scalars(select(SonarrSeason).where(SonarrSeason.season_number > 0)).all()
        assert all(r.monitored for r in numbered)  # specials are unmonitored in the fixture
    assert world.season_journal_state().unmonitored_by_toolkit == set()


def test_unmark_undoes_only_the_toolkits_marks(world, fake_sonarr):
    fake_sonarr.series[0]["seasons"][2]["monitored"] = False  # S2 pre-existing
    apply_world(world, fake_sonarr)
    policy = Policy(policy_version=1)
    with client() as c:
        raw, names = fresh(c)
        plan = plan_unmark_seasons(
            fresh=raw, tag_names=names, policy=policy, journal=world.season_journal_state()
        )
        assert [r.season_number for r in plan.monitor] == [1]
        assert plan.tag_removes == []  # S2 (the owner's mark) still keeps the tag meaningful
        result = apply_plan(plan, c, world, [], None)
    assert result.monitored == 1 and fake_sonarr.season_monitored(7, 1) is True
    assert fake_sonarr.season_monitored(7, 2) is False
    assert world.season_journal_state().unmonitored_by_toolkit == set()


# -- CLI -----------------------------------------------------------------------------------------


@pytest.fixture
def cli_world(fake_jellyfin, fake_sonarr, sonarr_env, tmp_path):
    seed(fake_jellyfin, fake_sonarr)
    (tmp_path / "policy.yaml").write_text(
        "policy_version: 1\nlibraries: [Movies, Shows]\n", encoding="utf-8"
    )
    db = tmp_path / "test.db"
    result = runner.invoke(app, ["scan", "--db", str(db)])
    assert result.exit_code == 0, result.output
    return db


def test_mark_seasons_dry_run_changes_nothing(cli_world, fake_sonarr):
    result = runner.invoke(app, ["mark", "--kind", "seasons", "--dry-run", "--db", str(cli_world)])
    assert result.exit_code == 0, result.output
    assert "Unmonitor 2 season(s)" in result.output and "Dry run" in result.output
    assert fake_sonarr.writes == []


def test_mark_seasons_asks_then_applies_and_logs(cli_world, fake_sonarr):
    refused = runner.invoke(app, ["mark", "--kind", "seasons", "--db", str(cli_world)], input="n\n")
    assert refused.exit_code == 1 and fake_sonarr.writes == []
    assert "Apply these 3 change(s) in Sonarr?" in refused.output
    applied = runner.invoke(app, ["mark", "--kind", "seasons", "--db", str(cli_world)], input="y\n")
    assert applied.exit_code == 0, applied.output
    assert "2 season(s) unmonitored, 0 re-monitored, 1 tag(s) added" in applied.output
    assert fake_sonarr.season_monitored(7, 2) is False and fake_sonarr.tag_labels(7) == ["deletion"]
    log = runner.invoke(app, ["tag-log", "--kind", "seasons", "--db", str(cli_world)])
    assert "unmonitor" in log.output and "Show s1 S01" in log.output and "tag_add" in log.output
    report = runner.invoke(app, ["report", "--kind", "seasons", "--db", str(cli_world)])
    assert "unmonitored 2" in report.output and "deletion_tagged 2" in report.output
    undone = runner.invoke(
        app, ["unmark", "--kind", "seasons", "--db", str(cli_world)], input="y\n"
    )
    assert undone.exit_code == 0, undone.output
    assert "2 season(s) re-monitored, 1 tag(s) removed" in undone.output
    assert fake_sonarr.season_monitored(7, 1) is True and fake_sonarr.tag_labels(7) == []


def test_mark_seasons_refuses_a_partial_scan(cli_world, fake_jellyfin, fake_sonarr):
    fake_jellyfin.item_failures[("u-family", "lib-tv")] = 500  # a coverage gap
    assert runner.invoke(app, ["scan", "--db", str(cli_world)]).exit_code == 0
    refused = runner.invoke(app, ["mark", "--kind", "seasons", "--yes", "--db", str(cli_world)])
    assert refused.exit_code == 1 and "shows scan (#2) is partial" in refused.output
    assert fake_sonarr.writes == []
    dry = runner.invoke(app, ["mark", "--kind", "seasons", "--dry-run", "--db", str(cli_world)])
    assert dry.exit_code == 0 and "Warning: The latest shows scan" in dry.output
    forced = runner.invoke(
        app, ["mark", "--kind", "seasons", "--yes", "--allow-partial", "--db", str(cli_world)]
    )
    assert forced.exit_code == 0 and fake_sonarr.season_monitored(7, 1) is True  # undecided


def test_mark_seasons_refuses_other_tags_and_names_series(cli_world, fake_sonarr):
    bad = runner.invoke(
        app, ["mark", "--kind", "seasons", "--tag", "transcode", "--db", str(cli_world)]
    )
    assert bad.exit_code == 2
    unknown = runner.invoke(app, ["mark", "Nope", "--kind", "seasons", "--db", str(cli_world)])
    assert unknown.exit_code == 2 and "No series titled" in unknown.output
    named = runner.invoke(
        app, ["mark", "Show s1", "--kind", "seasons", "--yes", "--db", str(cli_world)]
    )
    assert named.exit_code == 0, named.output


def test_keep_snooze_unkeep_a_season(cli_world, fake_sonarr):
    kept = runner.invoke(
        app, ["keep", "Show s1", "--season", "2", "--reason", "mine", "--db", str(cli_world)]
    )
    assert kept.exit_code == 0 and "Keep rule added for Show s1 (2015) season 2" in kept.output
    plan = runner.invoke(app, ["mark", "--kind", "seasons", "--dry-run", "--db", str(cli_world)])
    assert "Unmonitor 1 season(s)" in plan.output and "S02" not in plan.output
    report = runner.invoke(
        app, ["report", "--kind", "seasons", "--db", str(cli_world), "--format", "json"]
    )
    rows = {r["season_number"]: r for r in __import__("json").loads(report.stdout)["findings"]}
    assert rows[2]["category"] == "protected" and rows[2]["reasons"] == "keep"
    missing = runner.invoke(app, ["keep", "Show s1", "--season", "9", "--db", str(cli_world)])
    assert missing.exit_code == 2 and "no season 9" in missing.output
    snoozed = runner.invoke(
        app, ["snooze", "Show s1", "--season", "1", "--days", "3", "--db", str(cli_world)]
    )
    assert snoozed.exit_code == 0 and "Snoozed Show s1 (2015) season 1" in snoozed.output
    removed = runner.invoke(app, ["unkeep", "Show s1", "--season", "2", "--db", str(cli_world)])
    assert "Removed 1 exclusion(s)" in removed.output
