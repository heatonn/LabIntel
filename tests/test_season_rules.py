"""The regression suite for the season rules (decision 0016). Pure: no server, no database."""

from datetime import UTC, datetime, timedelta

import pytest
from dateutil.relativedelta import relativedelta

from jft.config import Policy
from jft.facts import EvidenceContext, ExclusionFact
from jft.rules import GIB, Category
from jft.season_facts import (
    SeasonFacts,
    SeasonUserStateFact,
    SonarrSeasonFact,
    SonarrSeriesFact,
)
from jft.season_report import listing_lines, scrub_users, sort_season_findings, to_csv, to_json
from jft.season_rules import Tier, engagement_threshold, evaluate_season, tier_of

NOW = datetime(2026, 11, 24, 12, 0, tzinfo=UTC)
CUTOFF = NOW - relativedelta(months=6)
LONG_AGO = datetime(2023, 6, 14, tzinfo=UTC)
USERS = ["u1", "u2", "u3"]


def policy(**overrides) -> Policy:
    return Policy(policy_version=1, **overrides)


def ctx(**overrides) -> EvidenceContext:
    base = dict(
        eval_time=NOW,
        scan_id=1,
        scan_status="complete",
        scan_fetched_at=NOW - timedelta(hours=1),
        in_scope_users=USERS,
    )
    return EvidenceContext(**{**base, **overrides})


def state(user: str, **overrides) -> SeasonUserStateFact:
    base = dict(
        user_id=user,
        user_name=f"user-{user}",
        episodes_played=0,
        episodes_in_progress=0,
        last_played_at=None,
        undated_plays=0,
        is_favorite=False,
        is_active=False,
    )
    return SeasonUserStateFact(**{**base, **overrides})


def watched(user: str, when: datetime, episodes: int = 10, **overrides) -> SeasonUserStateFact:
    """A user who watched `episodes` of the season, last at `when` (history, not activity)."""
    return state(user, episodes_played=episodes, last_played_at=when, **overrides)


def watching(user: str, when: datetime | None = None, episodes: int = 2) -> SeasonUserStateFact:
    """A user actively watching: as the facts loader marks it, is_active=True."""
    return state(
        user,
        episodes_played=episodes,
        last_played_at=when or NOW - timedelta(days=3),
        is_active=True,
    )


def sonarr_series(**overrides) -> SonarrSeriesFact:
    base = dict(
        sonarr_id=7, matched_by="tvdb", status="ended", ended=True, monitored=True, votes=8200
    )
    return SonarrSeriesFact(**{**base, **overrides})


def sonarr_season(**overrides) -> SonarrSeasonFact:
    base = dict(
        monitored=True,
        episode_count=10,
        total_episode_count=10,
        episode_file_count=10,
        size_on_disk=20 * GIB,
        previous_airing=LONG_AGO,
        next_airing=None,
        earliest_file_added_at=LONG_AGO,
        latest_file_added_at=LONG_AGO,
        files_observed=True,
    )
    return SonarrSeasonFact(**{**base, **overrides})


def facts(**overrides) -> SeasonFacts:
    """Season 2 of a three-season ended show, ten episodes, nobody watching anything."""
    base = dict(
        series_jellyfin_id="s1",
        series_title="Example",
        year=2015,
        season_number=2,
        season_jellyfin_id="s1-s2",
        library_names=["Shows"],
        first_seen_at=LONG_AGO,
        series_missing_since=None,
        season_missing_since=None,
        episode_count=10,
        latest_premiere=LONG_AGO,
        series_first_season=1,
        series_last_season=3,
        series_active_seasons=[],
        series_latest_added=LONG_AGO,
        states=[],
        users_checked=USERS,
        users_failed=[],
        sonarr_series=sonarr_series(),
        sonarr_season=sonarr_season(),
    )
    return SeasonFacts(**{**base, **overrides})


def run(f: SeasonFacts, p: Policy | None = None, c: EvidenceContext | None = None):
    return evaluate_season(f, c or ctx(), p or policy())


# -- the show as a unit -------------------------------------------------------------------------


def test_nobody_watching_makes_every_season_a_candidate_first_and_specials_included():
    for num, tier in ((0, Tier.SPECIALS), (1, Tier.FIRST), (2, Tier.INNER), (3, Tier.LAST)):
        f = run(facts(season_number=num))
        assert f.tier is tier and f.category is Category.NEVER_PLAYED, num
        assert f.reasons == ["never_played"] and "no one is actively watching" in f.explanation
        assert f.window_months == 6  # one window for every tier


def test_watched_long_ago_by_nobody_active_is_review_cleanup_for_the_show():
    f = run(facts(states=[watched("u1", LONG_AGO)]))
    assert f.category is Category.REVIEW_CLEANUP and f.reasons == ["show_inactive"]
    assert "by user-u1" in f.explanation and f.latest_activity == LONG_AGO


def test_the_season_being_watched_is_protected():
    f = run(facts(series_active_seasons=[2], states=[watching("u1")]))
    assert f.category is Category.PROTECTED and f.reasons == ["watching"]
    assert "1 user(s) actively watching this season" in f.explanation and f.users_active == 1


def test_seasons_after_the_watcher_are_kept_and_seasons_before_are_candidates():
    active = dict(series_active_seasons=[2])
    later = run(facts(**active, season_number=3))
    assert later.category is Category.PROTECTED and later.reasons == ["show_watched"]
    assert "watching S02" in later.explanation and "kept ahead of them" in later.explanation
    specials = run(facts(**active, season_number=0))
    assert specials.reasons == ["show_watched"] and "specials" in specials.explanation
    before_never = run(facts(**active, season_number=1))
    assert before_never.category is Category.NEVER_PLAYED
    assert "past it (on S02)" in before_never.explanation
    before_watched = run(facts(**active, season_number=1, states=[watched("u3", LONG_AGO)]))
    assert before_watched.category is Category.REVIEW_CLEANUP
    assert before_watched.reasons == ["behind_watchers"] and "on S02" in before_watched.explanation


def test_only_the_next_seasons_kept_ahead_stay():
    """On S2 of a five-season show with seasons_kept_ahead 1: S2 and S3 stay, S4 and S5 go."""
    five = dict(series_last_season=5, series_active_seasons=[2])
    assert run(facts(**five, season_number=3)).reasons == ["show_watched"]
    s4 = run(facts(**five, season_number=4))
    assert s4.category is Category.NEVER_PLAYED and "more than 1 season(s) ahead" in s4.explanation
    s5 = run(facts(**five, season_number=5, states=[watched("u1", LONG_AGO)]))
    assert s5.category is Category.REVIEW_CLEANUP and s5.reasons == ["beyond_watchers"]
    two_ahead = run(facts(**five, season_number=4), policy(seasons_kept_ahead=2))
    assert (
        two_ahead.reasons == ["show_watched"] and "2 season(s) kept ahead" in two_ahead.explanation
    )
    none_ahead = run(facts(**five, season_number=3), policy(seasons_kept_ahead=0))
    assert none_ahead.category is Category.NEVER_PLAYED


def test_keep_whole_show_when_watched_keeps_every_season_for_one_watcher():
    whole = policy(keep_whole_show_when_watched=True)
    five = dict(series_last_season=5, series_active_seasons=[2])
    for num in (1, 3, 4, 5):
        f = run(facts(**five, season_number=num), whole)
        assert f.category is Category.PROTECTED and f.reasons == ["show_watched"], num
        assert "whole show is kept" in f.explanation
    assert run(facts(**five, season_number=2, states=[watching("u1")]), whole).reasons == [
        "watching"
    ]
    # Nobody watching: the whole show still goes.
    assert (
        run(facts(series_last_season=5, season_number=1), whole).category is Category.NEVER_PLAYED
    )


def test_a_named_users_completed_season_is_kept_however_long_ago():
    done = [watched("u1", LONG_AGO, episodes=10)]  # all ten episodes
    assert run(facts(states=done)).category is Category.REVIEW_CLEANUP
    kept = run(facts(states=done), policy(protect_watched_users=["User-U1"]))
    assert kept.category is Category.PROTECTED and kept.reasons == ["watched_keep"]
    assert "user-u1" not in kept.explanation
    # Nine of ten is not completely watched.
    nearly = run(
        facts(states=[watched("u1", LONG_AGO, episodes=9)]),
        policy(protect_watched_users=["user-u1"]),
    )
    assert nearly.category is Category.REVIEW_CLEANUP
    other = run(facts(states=done), policy(protect_watched_users=["user-u2"]))
    assert other.category is Category.REVIEW_CLEANUP


def test_a_named_users_unfinished_season_is_kept_with_no_time_limit():
    partial = policy(protect_partially_watched_users=["user-u1"])
    some = run(facts(states=[watched("u1", LONG_AGO, episodes=4)]), partial)
    assert some.category is Category.PROTECTED and some.reasons == ["partial_keep"]
    three = run(facts(states=[watched("u1", LONG_AGO, episodes=3)]), partial)
    assert three.reasons == ["partial_keep"]  # exactly the threshold counts
    # Fewer than season_min_episodes_played is sampling, not watching: not kept.
    two = run(facts(states=[watched("u1", LONG_AGO, episodes=2)]), partial)
    assert two.category is Category.NEVER_PLAYED and two.reasons == ["sampled_only"]
    resume = run(
        facts(states=[state("u1", episodes_in_progress=1, last_played_at=LONG_AGO)]), partial
    )
    assert resume.category is Category.NEVER_PLAYED  # a paused first episode alone: no
    five = policy(protect_partially_watched_users=["user-u1"], season_min_episodes_played=5)
    assert run(facts(states=[watched("u1", LONG_AGO, episodes=4)]), five).reasons != [
        "partial_keep"
    ]  # the threshold is the policy's
    done = run(facts(states=[watched("u1", LONG_AGO, episodes=10)]), partial)
    assert done.category is Category.REVIEW_CLEANUP  # finished: the other list's business
    untouched = run(facts(states=[state("u1")]), partial)
    assert untouched.category is Category.NEVER_PLAYED


def test_two_watchers_each_keep_their_next_season_and_the_gap_goes():
    six = dict(series_last_season=6, series_active_seasons=[1, 5])
    assert run(facts(**six, season_number=2)).reasons == ["show_watched"]
    assert run(facts(**six, season_number=3)).category is Category.NEVER_PLAYED  # the gap
    assert run(facts(**six, season_number=6)).reasons == ["show_watched"]


def test_specials_follow_the_show():
    assert run(facts(season_number=0, series_active_seasons=[0])).reasons == ["show_watched"]
    assert run(facts(season_number=0)).category is Category.NEVER_PLAYED


# -- whole-show holds ---------------------------------------------------------------------------


def test_keep_rule_and_keep_tag_still_protect():
    ex = ExclusionFact(kind="keep", reason="rewatching", created_at=LONG_AGO, expires_at=None)
    assert run(facts(exclusions=[ex])).reasons == ["keep"]
    expired = ExclusionFact(kind="snooze", reason=None, created_at=LONG_AGO, expires_at=LONG_AGO)
    assert run(facts(exclusions=[expired])).category is Category.NEVER_PLAYED
    tagged = run(facts(sonarr_series=sonarr_series(tags=["1-noah", "keep"])))
    assert tagged.category is Category.PROTECTED and tagged.reasons == ["sonarr_keep_tag"]


def test_grace_period_holds_the_whole_show_from_its_newest_download():
    recent = NOW - relativedelta(months=1)
    f = run(facts(series_latest_added=recent, season_number=1))  # S1 old, newest season new
    assert f.category is Category.PROTECTED and f.reasons == ["recently_added"]
    assert "newest season arrived" in f.explanation and "3-month grace" in f.explanation
    past = run(facts(series_latest_added=NOW - relativedelta(months=4)))
    assert past.category is Category.NEVER_PLAYED
    two_months = NOW - relativedelta(months=2)
    shorter = run(facts(series_latest_added=two_months), policy(unwatched_grace_months=1))
    assert shorter.category is Category.NEVER_PLAYED
    on_the_line = run(facts(series_latest_added=two_months), policy(unwatched_grace_months=2))
    assert on_the_line.reasons == ["recently_added"]  # exactly on the boundary protects


def test_popularity_is_off_unless_the_policy_sets_it():
    off = run(facts(sonarr_series=sonarr_series(votes=2_700_000)))
    assert off.category is Category.NEVER_PLAYED  # the default is None: Breaking Bad goes too
    on = run(
        facts(sonarr_series=sonarr_series(votes=2_700_000)),
        policy(series_popular_min_votes=1_000_000),
    )
    assert on.reasons == ["popular"]
    none = run(
        facts(sonarr_series=sonarr_series(votes=2_700_000)), policy(series_popular_min_votes=None)
    )
    assert none.category is Category.NEVER_PLAYED
    switched_off = run(
        facts(sonarr_series=sonarr_series(votes=2_700_000)),
        policy(series_popular_min_votes=1_000_000, protect_popular=False),
    )
    assert switched_off.category is Category.NEVER_PLAYED  # the switch beats the threshold


def test_favourites_no_longer_protect_but_are_flagged():
    f = run(facts(states=[state("u2", is_favorite=True)]))
    assert f.category is Category.NEVER_PLAYED and "favorited" in f.flags
    fan_watching = run(facts(series_active_seasons=[2], states=[watching("u2")]))
    assert fan_watching.reasons == ["watching"]


def test_stale_resume_and_sampling_are_flags_not_protection():
    stale = run(facts(states=[state("u3", episodes_in_progress=1, last_played_at=LONG_AGO)]))
    assert stale.category is Category.NEVER_PLAYED and "stale_resume" in stale.flags
    sampled = run(facts(states=[watched("u1", LONG_AGO, episodes=1)]))
    assert sampled.reasons == ["sampled_only"] and "sampled" in sampled.flags
    assert sampled.users_sampled == 1 and sampled.users_engaged == 0


# -- the engagement threshold (history) ---------------------------------------------------------


def test_threshold_is_the_policy_number_or_the_whole_short_season():
    assert engagement_threshold(facts(), policy()) == 3
    assert engagement_threshold(facts(episode_count=2), policy()) == 2
    assert engagement_threshold(facts(), policy(season_min_episodes_played=5)) == 5
    assert engagement_threshold(facts(episode_count=0, sonarr_season=None), policy()) == 1


def test_never_played_versus_review_cleanup_is_decided_by_history():
    never = run(facts())
    assert never.reasons == ["never_played"] and "10 files, 20.0 GiB" in never.explanation
    assert "3 checked users" in never.explanation
    sampled = run(facts(states=[watched("u1", LONG_AGO, episodes=2)]))
    assert sampled.category is Category.NEVER_PLAYED and sampled.reasons == ["sampled_only"]
    watched_once = run(facts(states=[watched("u1", LONG_AGO, episodes=3)]))
    assert watched_once.category is Category.REVIEW_CLEANUP


def test_tiers_are_informational():
    assert tier_of(facts(season_number=0)) is Tier.SPECIALS
    assert tier_of(facts(season_number=1)) is Tier.FIRST
    assert tier_of(facts(season_number=2)) is Tier.INNER
    assert tier_of(facts(season_number=3)) is Tier.LAST
    assert (
        tier_of(facts(season_number=1, series_first_season=1, series_last_season=1)) is Tier.FIRST
    )


# -- doubt ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "overrides, reason",
    [
        (dict(sonarr_season=sonarr_season(episode_file_count=0, size_on_disk=0)), "no_files"),
        (dict(sonarr_series=None, sonarr_season=None, episode_count=0), "no_episodes"),
        (dict(episode_count=0), "not_in_jellyfin"),
        (dict(series_missing_since=LONG_AGO), "missing_from_server"),
        (dict(season_missing_since=LONG_AGO), "missing_from_server"),
        (dict(season_number=None, season_jellyfin_id=None), "no_season_number"),
        (dict(users_failed=["u2"]), "coverage_failed"),
        (dict(users_checked=[]), "no_users_checked"),
        (dict(states=[watched("u1", None, episodes=3, undated_plays=3)]), "playback_without_date"),
    ],
)
def test_doubts(overrides, reason):
    f = run(facts(**overrides))
    assert f.category is Category.INSUFFICIENT_DATA and reason in f.reasons


def test_stale_or_missing_scan_is_doubt():
    stale = run(facts(), c=ctx(scan_fetched_at=NOW - timedelta(hours=49)))
    assert stale.reasons == ["scan_stale"]
    none = run(facts(), c=ctx(scan_id=None, scan_fetched_at=None))
    assert none.reasons == ["no_scan"]


def test_doubt_beats_every_protection():
    f = run(facts(series_active_seasons=[2], users_failed=["u1"], states=[watching("u2")]))
    assert f.category is Category.INSUFFICIENT_DATA


# -- flags ---------------------------------------------------------------------------------------


def test_large_flag_marks_transcode_candidates():
    big = run(facts(sonarr_season=sonarr_season(size_on_disk=60 * GIB)))
    assert "large" in big.flags and big.category is Category.NEVER_PLAYED  # a flag, not a verdict
    assert "large" not in run(facts()).flags
    off = run(
        facts(sonarr_season=sonarr_season(size_on_disk=60 * GIB)), policy(large_season_gib=None)
    )
    assert "large" not in off.flags


def test_disposition_flags_follow_the_owners_sonarr_convention():
    off = sonarr_season(monitored=False)
    plain = run(facts(sonarr_season=off))
    assert "unmonitored" in plain.flags and "transcoded" not in plain.flags
    tagged = run(facts(sonarr_season=off, sonarr_series=sonarr_series(tags=["transcodedgoodqual"])))
    assert {"unmonitored", "transcoded"} <= set(tagged.flags)
    series_off = run(facts(sonarr_series=sonarr_series(monitored=False, tags=["transcoded"])))
    assert "transcoded" in series_off.flags and "unmonitored" not in series_off.flags
    tag_only = run(facts(sonarr_series=sonarr_series(tags=["transcoded"])))
    assert "transcoded" not in tag_only.flags
    other = run(facts(sonarr_series=sonarr_series(tags=["needtranscode", "deletion"])))
    assert {"needtranscode", "deletion_tagged"} <= set(other.flags)


def test_id_mismatch_and_episode_count_mismatch_flags():
    folder = run(facts(sonarr_series=sonarr_series(matched_by="folder")))
    assert "id_mismatch" in folder.flags
    double = run(facts(episode_count=30, sonarr_season=sonarr_season(episode_file_count=41)))
    assert "episode_count_mismatch" in double.flags
    close = run(facts(episode_count=9))
    assert "episode_count_mismatch" not in close.flags


def test_users_excluded_flag_and_date_added_fallback():
    assert "users_excluded" in run(facts(), c=ctx(excluded_users=["u9"])).flags
    f = run(facts(sonarr_season=sonarr_season(files_observed=False, earliest_file_added_at=None)))
    assert f.date_added == LONG_AGO and f.date_added_source == "first_seen"
    unmanaged = run(facts(sonarr_series=None, sonarr_season=None))
    assert unmanaged.date_added_source == "first_seen" and "unmanaged" in unmanaged.flags


# -- report helpers ------------------------------------------------------------------------------


def test_scrub_users_covers_the_sentence_forms():
    inactive = run(facts(states=[watched("u2", LONG_AGO)]))
    assert "user-u2" not in scrub_users(inactive).explanation
    assert scrub_users(inactive).latest_activity_user is None
    active = run(facts(series_active_seasons=[2], states=[watching("u1")]))
    assert "user-u1" in active.explanation and "user-u1" not in scrub_users(active).explanation


def test_sorting_and_exports():
    a = run(facts(season_number=1, states=[watched("u1", LONG_AGO)]))
    b = run(facts(sonarr_season=sonarr_season(size_on_disk=60 * GIB)))
    c = run(facts(season_number=3, states=[watched("u1", NOW - relativedelta(months=7))]))
    by_activity = sort_season_findings([c, a, b])
    assert [f.season_number for f in by_activity] == [2, 1, 3]  # never played first, then oldest
    by_size = sort_season_findings([c, a, b], "size")
    assert by_size[0].season_number == 2
    csv_text = to_csv([a, b, c])
    assert csv_text.startswith("kind,series_jellyfin_id,series_title,year,season_number")
    assert "users_active" in csv_text.splitlines()[0]
    assert csv_text.count("\n") == 4 and "user-u1" not in csv_text
    doc = to_json(ctx(), policy(), [a], include_users=True)
    assert '"kind": "seasons"' in doc and "user-u1" in doc and "active_min_episodes_played" in doc
    lines = listing_lines([b], include_users=False, limit=5)
    assert lines[0].startswith("- Example S02 (2015)  [inner, large")
