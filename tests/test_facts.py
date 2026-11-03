from datetime import UTC, datetime, timedelta

import pytest

from conftest import ADMIN_MOVIES, API_KEY, BASE_URL, FAMILY_MOVIES, radarr_movie, seed_library
from jft.config import Policy
from jft.db.schema import ExclusionKind
from jft.db.store import Store
from jft.facts import load_facts
from jft.jellyfin.client import JellyfinClient
from jft.radarr.client import RadarrClient
from jft.radarr.fetch import fetch_radarr
from jft.scan import fetch_snapshot

NOW = datetime(2026, 11, 3, 12, 0, tzinfo=UTC)


@pytest.fixture
def store(fake_jellyfin, tmp_path):
    seed_library(fake_jellyfin)
    store = Store(tmp_path / "test.db")
    scan_id = store.start_scan()
    with JellyfinClient(BASE_URL, API_KEY) as c:
        store.save_snapshot(fetch_snapshot(c), scan_id)
    return store


def by_id(facts):
    return {f.jellyfin_item_id: f for f in facts}


def test_context_reflects_latest_scan_and_user_scope(store):
    ctx, facts = load_facts(store, Policy(policy_version=1), NOW)
    assert ctx.scan_id == 1 and ctx.scan_status == "complete"
    assert ctx.in_scope_users == ["u-admin", "u-family", "u-kids"]
    assert ctx.excluded_users == [] and ctx.missing_users == []
    assert len(facts) == 3


def test_user_scope_list_excludes_the_rest(store):
    ctx, facts = load_facts(store, Policy(policy_version=1, user_scope=["u-admin"]), NOW)
    assert ctx.in_scope_users == ["u-admin"]
    assert ctx.excluded_users == ["u-family", "u-kids"]
    m1 = by_id(facts)["m1"]
    assert [st.user_id for st in m1.states] == ["u-admin"]


def test_users_checked_follows_coverage(store):
    _, facts = load_facts(store, Policy(policy_version=1), NOW)
    f = by_id(facts)
    assert f["m1"].users_checked == ["u-admin", "u-family"]  # kids has no access
    assert f["m3"].users_checked == ["u-admin"]  # 4K library: admin only
    assert f["m1"].users_failed == []


def test_failed_user_shows_up_in_users_failed(store, fake_jellyfin):
    fake_jellyfin.item_failures[FAMILY_MOVIES] = 500
    scan2 = store.start_scan()
    with JellyfinClient(BASE_URL, API_KEY) as c:
        store.save_snapshot(fetch_snapshot(c), scan2)
    ctx, facts = load_facts(store, Policy(policy_version=1), NOW)
    assert ctx.scan_id == 2 and ctx.scan_status == "partial"
    f = by_id(facts)
    assert f["m1"].users_failed == ["u-family"]
    assert f["m3"].users_failed == []
    # family's old state (from scan 1) is still there as evidence
    fam = next(st for st in f["m1"].states if st.user_id == "u-family")
    assert fam.is_favorite and fam.observed_scan_id == 1


def test_states_sources_and_dates_are_loaded(store):
    _, facts = load_facts(store, Policy(policy_version=1), NOW)
    m1 = by_id(facts)["m1"]
    assert m1.library_names == ["Movies"]
    assert m1.sources[0].size_bytes == 19_756_849_152 and m1.sources[0].height == 1080
    admin = next(st for st in m1.states if st.user_id == "u-admin")
    assert admin.play_count == 1 and admin.last_played_at.year == 2025
    assert m1.date_created.year == 2023 and m1.first_seen_at.tzinfo is not None


def test_exclusions_are_loaded_until_removed(store):
    store.add_exclusion("m2", ExclusionKind.KEEP, "family", None)
    store.add_exclusion("m2", ExclusionKind.SNOOZE, None, NOW + timedelta(days=30))
    _, facts = load_facts(store, Policy(policy_version=1), NOW)
    assert sorted(ex.kind for ex in by_id(facts)["m2"].exclusions) == ["keep", "snooze"]
    assert store.remove_exclusions("m2") == 2
    _, facts = load_facts(store, Policy(policy_version=1), NOW)
    assert by_id(facts)["m2"].exclusions == []


def test_exclusion_for_unknown_movie_is_an_error(store):
    with pytest.raises(ValueError, match="no movie"):
        store.add_exclusion("nope", ExclusionKind.KEEP)


def test_radarr_facts_are_attached(store, fake_radarr):
    fake_radarr.movies["hd"] = [radarr_movie(1, 1)]
    fake_radarr.movies["4k"] = [
        radarr_movie(
            9,
            1,
            movieFile={
                **radarr_movie(9, 1)["movieFile"],
                "quality": {"quality": {"name": "Bluray-2160p", "resolution": 2160}},
            },
        )
    ]
    clients = [
        RadarrClient("hd", "http://radarr-hd.test:7878", "k"),
        RadarrClient("4k", "http://radarr-4k.test:7878", "k"),
    ]
    store.save_radarr(fetch_radarr(clients), store.start_scan())
    _, facts = load_facts(store, Policy(policy_version=1), NOW)
    m1 = by_id(facts)["m1"]
    assert sorted(r.instance for r in m1.radarr) == ["4k", "hd"]
    assert {r.resolution for r in m1.radarr} == {1080, 2160}
    assert by_id(facts)["m2"].radarr == []


def test_no_usable_scan_gives_empty_context(tmp_path):
    store = Store(tmp_path / "empty.db")
    ctx, facts = load_facts(store, Policy(policy_version=1), NOW)
    assert ctx.scan_id is None and facts == []


def test_sees_states_from_scan_ids(store, fake_jellyfin):
    fake_jellyfin.items[ADMIN_MOVIES][1]["UserData"]["Played"] = True
    fake_jellyfin.items[ADMIN_MOVIES][1]["UserData"]["PlayCount"] = 1
    fake_jellyfin.items[ADMIN_MOVIES][1]["UserData"]["LastPlayedDate"] = (
        "2026-10-01T00:00:00.0000000Z"
    )
    scan2 = store.start_scan()
    with JellyfinClient(BASE_URL, API_KEY) as c:
        store.save_snapshot(fetch_snapshot(c), scan2)
    _, facts = load_facts(store, Policy(policy_version=1), NOW)
    admin = next(st for st in by_id(facts)["m2"].states if st.user_id == "u-admin")
    assert admin.last_played_at == datetime(2026, 10, 1, tzinfo=UTC) and admin.observed_scan_id == 2
