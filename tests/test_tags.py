"""V0.1.1: the write allowlist, tag reconciliation, the journal, and the mark commands."""

import json
from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from typer.testing import CliRunner

from conftest import (
    API_KEY,
    BASE_URL,
    FAMILY_MOVIES,
    RADARR_KEYS,
    RADARR_URLS,
    radarr_movie,
    seed_library,
)
from jft.cli import app
from jft.config import Policy
from jft.db.schema import Movie, RadarrMovie
from jft.db.store import Store
from jft.facts import load_facts
from jft.http import ReadOnlyViolation
from jft.jellyfin.client import JellyfinClient
from jft.radarr.client import RadarrClient
from jft.radarr.fetch import fetch_radarr
from jft.radarr.tags import apply_plan, describe, plan_tags, plan_unmark
from jft.rules import Category, evaluate_all
from jft.scan import fetch_snapshot

TAGS = {"deletion", "transcode"}
runner = CliRunner()


def client(name="hd", writable=True) -> RadarrClient:
    return RadarrClient(
        name, RADARR_URLS[name], RADARR_KEYS[name], writable_tags=TAGS if writable else None
    )


def clients() -> dict[str, RadarrClient]:
    return {"hd": client("hd"), "4k": client("4k")}


# -- the allowlist -----------------------------------------------------------------------


def test_readonly_client_still_refuses_every_write(fake_radarr):
    with client(writable=False) as c, pytest.raises(ReadOnlyViolation):
        c.http.post("/api/v3/tag", json={"label": "deletion"})
    assert fake_radarr.writes == []


def test_create_tag_is_allowed_only_for_writable_labels(fake_radarr):
    with client() as c:
        assert c.ensure_tag("deletion") == 2  # already exists in the fake
        new_id = c.ensure_tag("transcode")
        assert new_id == 3
        with pytest.raises(ReadOnlyViolation):
            c.http.post("/api/v3/tag", json={"label": "something-else"})
        with pytest.raises(ReadOnlyViolation):
            c.http.post("/api/v3/tag", json={"label": "deletion", "extra": 1})
    assert fake_radarr.writes == []  # both existed; nothing was sent


def test_editor_is_allowed_only_for_tag_changes(fake_radarr):
    fake_radarr.movies["hd"] = [radarr_movie(1, 1)]
    with client() as c:
        tag_id = c.ensure_tag("deletion")
        c.apply_tag([1], tag_id, "add")
        assert fake_radarr.tag_labels("hd", 1) == ["deletion"]
        for bad in (
            {"movieIds": [1], "tags": [tag_id], "applyTags": "replace"},
            {"movieIds": [1], "tags": [tag_id], "applyTags": "add", "monitored": False},
            {"movieIds": [1], "tags": [99], "applyTags": "add"},  # not a writable tag id
            {"movieIds": [1], "tags": [], "applyTags": "add"},
            {"movieIds": ["1"], "tags": [tag_id], "applyTags": "add"},
        ):
            with pytest.raises(ReadOnlyViolation):
                c.http.put("/api/v3/movie/editor", json=bad)
        with pytest.raises(ReadOnlyViolation):
            c.http.put("/api/v3/movie/1", json={"id": 1, "tags": [tag_id]})
        with pytest.raises(ReadOnlyViolation):
            c.http.delete("/api/v3/movie/1")
        with pytest.raises(ValueError):
            c.apply_tag([1], tag_id, "replace")
    assert [w[1] for w in fake_radarr.writes] == ["PUT"]


def test_tag_ids_must_be_learned_before_a_write(fake_radarr):
    """A client that never fetched tags cannot guess an id into the allowlist."""
    with client() as c, pytest.raises(ReadOnlyViolation):
        c.http.put("/api/v3/movie/editor", json={"movieIds": [1], "tags": [2], "applyTags": "add"})


# -- planning ----------------------------------------------------------------------------

NOW = datetime(2026, 11, 3, 12, 0, tzinfo=UTC)


@pytest.fixture
def world(fake_jellyfin, fake_radarr, tmp_path):
    """Three movies scanned and saved; m1 watched long ago, m2 never played, m3 in 4K."""
    seed_library(fake_jellyfin)
    # make m2 old and unwatched: no resume position, first seen long ago (set below)
    fake_jellyfin.items[FAMILY_MOVIES][1]["UserData"]["PlaybackPositionTicks"] = 0
    fake_radarr.movies["hd"] = [radarr_movie(1, 1), radarr_movie(2, 2)]
    fake_radarr.movies["4k"] = [radarr_movie(9, 3)]
    store = Store(tmp_path / "test.db")
    scan_id = store.start_scan()
    with JellyfinClient(BASE_URL, API_KEY) as c:
        store.save_snapshot(fetch_snapshot(c), scan_id)
    store.save_radarr(fetch_radarr(list(clients().values())), scan_id)
    with store.session() as s:
        for m in s.scalars(select(Movie)).all():
            m.first_seen_at = datetime(2020, 1, 1, tzinfo=UTC)
        s.commit()
    return store, scan_id


def findings_for(store):
    policy = Policy(policy_version=1)
    ctx, facts = load_facts(store, policy, datetime.now(UTC))
    return policy, ctx, evaluate_all(facts, ctx, policy)


def test_candidates_are_review_and_never_played_with_a_file(world, fake_radarr):
    store, _ = world
    policy, _, findings = findings_for(store)
    cats = {f.jellyfin_item_id: f.category for f in findings}
    assert cats == {
        "m1": Category.PROTECTED,
        "m2": Category.NEVER_PLAYED,
        "m3": Category.NEVER_PLAYED,
    }
    plan = plan_tags(
        tag="deletion",
        findings=findings,
        rows=store.radarr_rows(),
        fresh=fetch_radarr(list(clients().values())),
        policy=policy,
    )
    assert [(r.instance, r.radarr_id) for r in plan.adds] == [("4k", 9), ("hd", 2)]
    assert plan.removes == [] and plan.conflicts == [] and plan.kept == []


def test_keep_tag_skips_and_strips(world, fake_radarr):
    store, _ = world
    fake_radarr.movies["hd"][1]["tags"] = [1, 2]  # m2: keep + deletion set by hand
    policy, _, findings = findings_for(store)
    plan = plan_tags(
        tag="deletion",
        findings=findings,
        rows=store.radarr_rows(),
        fresh=fetch_radarr(list(clients().values())),
        policy=policy,
    )
    assert [r.radarr_id for r in plan.kept] == [2]
    assert [r.radarr_id for r in plan.removes] == [2]  # deletion comes off a kept movie
    assert [r.radarr_id for r in plan.adds] == [9]


def test_hand_removed_tag_is_reapplied(world, fake_radarr):
    store, scan_id = world
    policy, ctx, findings = findings_for(store)
    cl = clients()
    plan = plan_tags(
        tag="deletion",
        findings=findings,
        rows=store.radarr_rows(),
        fresh=fetch_radarr(list(cl.values())),
        policy=policy,
    )
    apply_plan(plan, cl, store, findings, scan_id)
    assert fake_radarr.tag_labels("hd", 2) == ["deletion"]

    fake_radarr.movies["hd"][1]["tags"] = []  # owner untags m2 in Radarr
    plan2 = plan_tags(
        tag="deletion",
        findings=findings,
        rows=store.radarr_rows(),
        fresh=fetch_radarr(list(cl.values())),
        policy=policy,
    )
    assert [r.radarr_id for r in plan2.adds] == [2]
    apply_plan(plan2, cl, store, findings, scan_id)
    assert fake_radarr.tag_labels("hd", 2) == ["deletion"]


def test_tag_is_removed_when_a_movie_stops_qualifying(world, fake_radarr):
    store, scan_id = world
    policy, ctx, findings = findings_for(store)
    cl = clients()
    apply_plan(
        plan_tags(
            tag="deletion",
            findings=findings,
            rows=store.radarr_rows(),
            fresh=fetch_radarr(list(cl.values())),
            policy=policy,
        ),
        cl,
        store,
        findings,
        scan_id,
    )
    store.add_exclusion("m2", "keep", "changed my mind")
    policy, ctx, findings = findings_for(store)
    plan = plan_tags(
        tag="deletion",
        findings=findings,
        rows=store.radarr_rows(),
        fresh=fetch_radarr(list(cl.values())),
        policy=policy,
    )
    assert [r.radarr_id for r in plan.removes] == [2]
    apply_plan(plan, cl, store, findings, scan_id)
    assert fake_radarr.tag_labels("hd", 2) == []


def test_exclusivity_blocks_without_replace_and_swaps_with_it(world, fake_radarr):
    store, scan_id = world
    fake_radarr.movies["hd"][1]["tags"] = [3]  # m2 marked transcode
    policy, ctx, findings = findings_for(store)
    cl = clients()
    fresh = fetch_radarr(list(cl.values()))
    blocked = plan_tags(
        tag="deletion", findings=findings, rows=store.radarr_rows(), fresh=fresh, policy=policy
    )
    assert [(r.radarr_id, old) for r, old in blocked.conflicts] == [(2, "transcode")]
    assert [r.radarr_id for r in blocked.adds] == [9]
    swapped = plan_tags(
        tag="deletion",
        findings=findings,
        rows=store.radarr_rows(),
        fresh=fresh,
        policy=policy,
        replace=True,
    )
    assert [(r.radarr_id, old) for r, old in swapped.replaces] == [(2, "transcode")]
    apply_plan(swapped, cl, store, findings, scan_id)
    assert fake_radarr.tag_labels("hd", 2) == ["deletion"]


def test_only_instance_and_only_items(world, fake_radarr):
    store, _ = world
    policy, _, findings = findings_for(store)
    fresh = fetch_radarr(list(clients().values()))
    just_4k = plan_tags(
        tag="deletion",
        findings=findings,
        rows=store.radarr_rows(),
        fresh=fresh,
        policy=policy,
        only_instance="4k",
    )
    assert [r.instance for r in just_4k.adds] == ["4k"]
    just_m2 = plan_tags(
        tag="deletion",
        findings=findings,
        rows=store.radarr_rows(),
        fresh=fresh,
        policy=policy,
        only_items={"m2"},
    )
    assert [r.radarr_id for r in just_m2.adds] == [2]


def test_failed_instance_is_left_alone(world, fake_radarr):
    store, _ = world
    fake_radarr.failures["4k"] = 500
    policy, _, findings = findings_for(store)
    plan = plan_tags(
        tag="deletion",
        findings=findings,
        rows=store.radarr_rows(),
        fresh=fetch_radarr(list(clients().values())),
        policy=policy,
    )
    assert [r.instance for r in plan.adds] == ["hd"]


def test_journal_records_every_row_and_mirrors_tags(world, fake_radarr):
    store, scan_id = world
    policy, ctx, findings = findings_for(store)
    cl = clients()
    plan = plan_tags(
        tag="deletion",
        findings=findings,
        rows=store.radarr_rows(),
        fresh=fetch_radarr(list(cl.values())),
        policy=policy,
    )
    result = apply_plan(plan, cl, store, findings, scan_id)
    assert (result.added, result.removed, result.failed) == (2, 0, 0)
    log = store.tag_actions()
    assert sorted((a.instance, a.radarr_id, a.action, a.ok) for a in log) == [
        ("4k", 9, "add", True),
        ("hd", 2, "add", True),
    ]
    assert all(a.category == "never_played" and a.scan_id == scan_id and a.explanation for a in log)
    with store.session() as s:
        row = s.scalar(select(RadarrMovie).where(RadarrMovie.radarr_id == 2))
    assert row.tags == ["deletion"]


def test_failed_write_is_journalled_not_raised(world, fake_radarr):
    store, scan_id = world
    policy, ctx, findings = findings_for(store)
    cl = clients()
    plan = plan_tags(
        tag="deletion",
        findings=findings,
        rows=store.radarr_rows(),
        fresh=fetch_radarr(list(cl.values())),
        policy=policy,
    )
    fake_radarr.failures["4k"] = 500  # fails after planning, during the write
    result = apply_plan(plan, cl, store, findings, scan_id)
    assert (result.added, result.failed) == (1, 1)
    failed = [a for a in store.tag_actions() if not a.ok]
    assert len(failed) == 1 and failed[0].instance == "4k" and "500" in failed[0].error


def test_tag_stays_when_the_movie_is_undecided(world, fake_radarr):
    """A partial scan makes movies insufficient_data; that must not strip their tags."""
    store, _ = world
    fake_radarr.movies["hd"][1]["tags"] = [2]  # m2 carries 'deletion'
    policy, _, findings = findings_for(store)
    doubted = [
        f.model_copy(
            update={"category": Category.INSUFFICIENT_DATA, "reasons": ["coverage_failed"]}
        )
        for f in findings
    ]
    plan = plan_tags(
        tag="deletion",
        findings=doubted,
        rows=store.radarr_rows(),
        fresh=fetch_radarr(list(clients().values())),
        policy=policy,
    )
    assert plan.removes == [] and plan.adds == [] and plan.undecided == 1
    assert "undecided (insufficient data); their tag stays" in "\n".join(describe(plan, doubted))


def test_mark_refuses_a_partial_scan(cli_world, fake_radarr):
    from jft.db.schema import ScanRun

    with cli_world.session() as s:
        s.scalar(select(ScanRun)).status = "partial"
        s.commit()
    refused = runner.invoke(app, ["mark", "--yes", "--db", str(cli_world.path)])
    assert refused.exit_code == 1 and "movie scan (#1) is partial" in refused.output
    assert fake_radarr.writes == []
    dry = runner.invoke(app, ["mark", "--dry-run", "--db", str(cli_world.path)])
    assert dry.exit_code == 0 and "Warning: The latest movie scan" in dry.output
    forced = runner.invoke(app, ["mark", "--yes", "--allow-partial", "--db", str(cli_world.path)])
    assert forced.exit_code == 0, forced.output


def test_unmark_plans_removals_only(world, fake_radarr):
    store, _ = world
    fake_radarr.movies["hd"][0]["tags"] = [2]
    fake_radarr.movies["hd"][1]["tags"] = [2]
    plan = plan_unmark(
        tag="deletion", rows=store.radarr_rows(), fresh=fetch_radarr(list(clients().values()))
    )
    assert sorted(r.radarr_id for r in plan.removes) == [1, 2] and plan.adds == []
    only = plan_unmark(
        tag="deletion",
        rows=store.radarr_rows(),
        fresh=fetch_radarr(list(clients().values())),
        only_items={"m1"},
    )
    assert [r.radarr_id for r in only.removes] == [1]


def test_describe_lists_reasons():
    assert describe(plan_unmark(tag="deletion", rows=[], fresh=fetch_radarr([])), [])[0].startswith(
        "Nothing to do"
    )


# -- the commands --------------------------------------------------------------------------


@pytest.fixture
def cli_world(world, radarr_env, tmp_path, monkeypatch):
    store, _ = world
    monkeypatch.setenv("JFT_DB", str(store.path))
    return store


def test_mark_dry_run_changes_nothing(cli_world, fake_radarr):
    result = runner.invoke(app, ["mark", "--dry-run", "--db", str(cli_world.path)])
    assert result.exit_code == 0, result.output
    assert "Add 'deletion' to 2 row(s)" in result.output
    assert fake_radarr.writes == []


def test_mark_asks_then_applies(cli_world, fake_radarr):
    refused = runner.invoke(app, ["mark", "--db", str(cli_world.path)], input="n\n")
    assert refused.exit_code == 1 and fake_radarr.writes == []
    applied = runner.invoke(app, ["mark", "--db", str(cli_world.path)], input="y\n")
    assert applied.exit_code == 0, applied.output
    assert "2 tag(s) added, 0 removed, 0 failed" in applied.output
    assert fake_radarr.tag_labels("hd", 2) == ["deletion"] and fake_radarr.tag_labels("4k", 9) == [
        "deletion"
    ]
    again = runner.invoke(app, ["mark", "--yes", "--db", str(cli_world.path)])
    assert again.exit_code == 0 and "Nothing to do" in again.output
    log = runner.invoke(app, ["tag-log", "--db", str(cli_world.path)])
    assert log.output.count("add    'deletion'") == 2


def test_mark_refuses_unknown_tag_and_stale_scan(cli_world, fake_radarr):
    bad = runner.invoke(app, ["mark", "--tag", "whatever", "--db", str(cli_world.path)])
    assert bad.exit_code == 2
    with cli_world.session() as s:
        from jft.db.schema import ScanRun

        run = s.scalar(select(ScanRun))
        run.fetched_at = datetime(2026, 1, 1, tzinfo=UTC)
        s.commit()
    stale = runner.invoke(app, ["mark", "--yes", "--db", str(cli_world.path)])
    assert stale.exit_code == 1 and "run `jft scan`" in stale.output
    assert fake_radarr.writes == []


def test_mark_transcode_needs_explicit_movies(cli_world, fake_radarr):
    result = runner.invoke(
        app, ["mark", "--tag", "transcode", "--yes", "--db", str(cli_world.path)]
    )
    assert result.exit_code == 2 and "Compression Lab" in result.output
    ok = runner.invoke(
        app, ["mark", "m2", "--tag", "transcode", "--yes", "--db", str(cli_world.path)]
    )
    assert ok.exit_code == 0, ok.output
    assert fake_radarr.tag_labels("hd", 2) == ["transcode"]
    blocked = runner.invoke(app, ["mark", "--yes", "--db", str(cli_world.path)])
    assert blocked.exit_code == 1 and "pass --replace" in blocked.output
    swapped = runner.invoke(app, ["mark", "--yes", "--replace", "--db", str(cli_world.path)])
    assert swapped.exit_code == 0, swapped.output
    assert fake_radarr.tag_labels("hd", 2) == ["deletion"]


def test_unmark_command(cli_world, fake_radarr):
    runner.invoke(app, ["mark", "--yes", "--db", str(cli_world.path)])
    result = runner.invoke(app, ["unmark", "m2", "--yes", "--db", str(cli_world.path)])
    assert result.exit_code == 0, result.output
    assert fake_radarr.tag_labels("hd", 2) == [] and fake_radarr.tag_labels("4k", 9) == ["deletion"]
    everything = runner.invoke(app, ["unmark", "--yes", "--db", str(cli_world.path)])
    assert everything.exit_code == 0 and fake_radarr.tag_labels("4k", 9) == []


def test_report_sees_tags_after_mark(cli_world, fake_radarr):
    runner.invoke(app, ["mark", "--yes", "--db", str(cli_world.path)])
    result = runner.invoke(app, ["report", "--format", "json", "--db", str(cli_world.path)])
    rows = {f["title"]: f for f in json.loads(result.stdout)["findings"]}
    assert rows["Movie m2"]["radarr_tags"] == "deletion"
