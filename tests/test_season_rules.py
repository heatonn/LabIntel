"""V0.2 M3: the regression suite for the season rules. Pure: no server, no database."""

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

NOW = datetime(2026, 11, 4, 12, 0, tzinfo=UTC)
CUTOFF = NOW - relativedelta(months=6)
FIRST_CUTOFF = NOW - relativedelta(months=12)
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
    )
    return SeasonUserStateFact(**{**base, **overrides})


def watched(user: str, when: datetime, episodes: int = 10, **overrides) -> SeasonUserStateFact:
    return state(user, episodes_played=episodes, last_played_at=when, **overrides)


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
    """An inner season (2 of 3) of an ended show, ten episodes, nothing watched."""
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
        states=[],
        users_checked=USERS,
        users_failed=[],
        sonarr_series=sonarr_series(),
        sonarr_season=sonarr_season(),
    )
    return SeasonFacts(**{**base, **overrides})


def run(f: SeasonFacts, p: Policy | None = None, c: EvidenceContext | None = None):
    return evaluate_season(f, c or ctx(), p or policy())


# -- tiers and windows -----------------------------------------------------------------------


def test_tiers():
    assert tier_of(facts(season_number=0)) is Tier.SPECIALS
    assert tier_of(facts(season_number=1)) is Tier.FIRST
    assert tier_of(facts(season_number=2)) is Tier.INNER
    assert tier_of(facts(season_number=3)) is Tier.LAST
    single = facts(season_number=1, series_first_season=1, series_last_season=1)
    assert tier_of(single) is Tier.FIRST  # first wins the window; the ongoing check still runs


def test_specials_are_never_candidates():
    f = run(facts(season_number=0))
    assert f.category is Category.PROTECTED and f.reasons == ["specials"]


def test_first_season_gets_the_longer_window():
    eight_months_ago = NOW - relativedelta(months=8)
    inner = run(facts(states=[watched("u1", eight_months_ago)]))
    first = run(facts(season_number=1, states=[watched("u1", eight_months_ago)]))
    assert inner.category is Category.REVIEW_CLEANUP and inner.window_months == 6
    assert first.category is Category.PROTECTED and first.reasons == ["recent_activity"]
    assert first.window_months == 12 and first.cutoff == FIRST_CUTOFF


def test_last_season_that_finished_long_ago_is_an_inner_season_for_cleanup():
    f = run(facts(season_number=3, states=[watched("u1", LONG_AGO)]))
    assert f.tier is Tier.LAST and f.category is Category.REVIEW_CLEANUP
    assert f.window_months == 6


# -- the engagement threshold ----------------------------------------------------------------


def test_threshold_is_the_policy_number_or_the_whole_short_season():
    assert engagement_threshold(facts(), policy()) == 3
    assert engagement_threshold(facts(episode_count=2), policy()) == 2
    assert engagement_threshold(facts(), policy(season_min_episodes_played=5)) == 5
    assert engagement_threshold(facts(episode_count=0, sonarr_season=None), policy()) == 1


def test_two_played_episodes_is_sampling_not_viewing():
    sampled = run(facts(states=[watched("u1", NOW - timedelta(days=1), episodes=2)]))
    assert sampled.category is Category.NEVER_PLAYED and sampled.reasons == ["sampled_only"]
    assert "sampled" in sampled.flags and sampled.users_sampled == 1
    assert sampled.latest_activity is None  # sampling does not count as activity
    engaged = run(facts(states=[watched("u1", NOW - timedelta(days=1), episodes=3)]))
    assert engaged.category is Category.PROTECTED and engaged.reasons == ["in_progress"]
    assert engaged.latest_activity == NOW - timedelta(days=1) and engaged.users_engaged == 1
    finished = run(facts(states=[watched("u1", NOW - timedelta(days=1), episodes=10)]))
    assert finished.reasons == ["recent_activity"]


def test_short_season_counts_when_every_episode_is_played():
    f = run(facts(episode_count=2, states=[watched("u1", NOW - timedelta(days=1), episodes=2)]))
    assert f.category is Category.PROTECTED and f.reasons == ["recent_activity"]


def test_latest_activity_comes_from_engaged_users_only():
    f = run(
        facts(
            states=[
                watched("u1", LONG_AGO, episodes=10),
                watched("u2", NOW - timedelta(days=2), episodes=1),
            ]
        )
    )
    assert f.category is Category.REVIEW_CLEANUP
    assert f.latest_activity == LONG_AGO and f.latest_activity_user == "user-u1"
    assert f.users_engaged == 1 and f.users_sampled == 1


# -- protections -------------------------------------------------------------------------------


def test_resume_position_protects_while_fresh_or_undated():
    f = run(facts(states=[state("u3", episodes_in_progress=1)]))
    assert f.category is Category.PROTECTED and f.reasons == ["in_progress"]
    fresh = state("u3", episodes_in_progress=1, last_played_at=NOW - timedelta(days=10))
    assert run(facts(states=[fresh])).reasons == ["in_progress"]
    stale = state("u3", episodes_in_progress=1, last_played_at=NOW - relativedelta(months=9))
    f = run(facts(states=[stale]))
    assert f.category is Category.NEVER_PLAYED and "stale_resume" in f.flags


def test_partway_engaged_user_keeps_the_season_whatever_the_date():
    f = run(facts(states=[watched("u1", LONG_AGO, episodes=5)]))
    assert f.reasons == ["in_progress"]


def test_engaged_user_partway_through_protects_but_a_sampler_does_not():
    partway = run(facts(states=[watched("u1", LONG_AGO, episodes=4)]))
    assert partway.category is Category.PROTECTED and partway.reasons == ["in_progress"]
    assert "4 of 10 episodes" in partway.explanation
    sampler = run(facts(states=[watched("u1", LONG_AGO, episodes=1)]))
    assert sampler.category is Category.NEVER_PLAYED


def test_finished_season_is_not_in_progress():
    f = run(facts(states=[watched("u1", LONG_AGO, episodes=10)]))
    assert f.category is Category.REVIEW_CLEANUP


def test_favorite_protects_watched_seasons_and_the_next_one_only():
    fan_watched = run(facts(states=[watched("u2", LONG_AGO, is_favorite=True)]))
    assert fan_watched.category is Category.PROTECTED and fan_watched.reasons == ["favorite"]
    fan_next = run(facts(states=[state("u2", is_favorite=True, is_next_for_user=True)]))
    assert fan_next.reasons == ["favorite"] and "up to it" in fan_next.explanation
    fan_resume = run(facts(states=[state("u2", is_favorite=True, episodes_in_progress=1)]))
    assert fan_resume.reasons == ["favorite"]
    not_reached = run(facts(states=[state("u2", is_favorite=True)]))
    assert not_reached.category is Category.NEVER_PLAYED and "favorited" in not_reached.flags
    sampled = run(facts(states=[watched("u2", LONG_AGO, episodes=1, is_favorite=True)]))
    assert sampled.category is Category.NEVER_PLAYED  # sampling is not watching, even for a fan
    off = run(
        facts(states=[watched("u2", LONG_AGO, is_favorite=True)]), policy(protect_favorites=False)
    )
    assert off.category is Category.REVIEW_CLEANUP


def test_keep_tag_on_the_series_protects():
    f = run(facts(sonarr_series=sonarr_series(tags=["1-noah", "keep"])))
    assert f.category is Category.PROTECTED and f.reasons == ["sonarr_keep_tag"]


def test_season_keep_rule_protects():
    ex = ExclusionFact(kind="keep", reason="rewatching", created_at=LONG_AGO, expires_at=None)
    f = run(facts(exclusions=[ex]))
    assert f.category is Category.PROTECTED and f.reasons == ["keep"]
    expired = ExclusionFact(kind="snooze", reason=None, created_at=LONG_AGO, expires_at=LONG_AGO)
    assert run(facts(exclusions=[expired])).category is Category.NEVER_PLAYED


def test_ongoing_last_season():
    last = dict(season_number=3)
    airing = run(facts(**last, sonarr_season=sonarr_season(next_airing=NOW + timedelta(days=3))))
    assert airing.category is Category.PROTECTED and airing.reasons == ["ongoing"]
    recent = run(
        facts(**last, sonarr_season=sonarr_season(previous_airing=NOW - relativedelta(months=2)))
    )
    assert recent.reasons == ["ongoing"] and "aired 2026-09-04" in recent.explanation
    by_premiere = run(
        facts(**last, latest_premiere=NOW - relativedelta(months=5), sonarr_season=sonarr_season())
    )
    assert by_premiere.reasons == ["ongoing"]
    old = run(
        facts(**last, sonarr_season=sonarr_season(previous_airing=NOW - relativedelta(months=8)))
    )
    assert old.category is Category.NEVER_PLAYED
    inner = run(facts(sonarr_season=sonarr_season(next_airing=NOW + timedelta(days=3))))
    assert inner.category is Category.NEVER_PLAYED  # only the last season can be ongoing


def test_continuing_show_with_no_airing_dates_is_ongoing_ended_show_is_not():
    no_dates = sonarr_season(previous_airing=None)
    continuing = run(
        facts(
            season_number=3,
            latest_premiere=None,
            sonarr_series=sonarr_series(status="continuing", ended=False),
            sonarr_season=no_dates,
        )
    )
    assert continuing.reasons == ["ongoing"] and "no airing dates" in continuing.explanation
    ended = run(facts(season_number=3, latest_premiere=None, sonarr_season=no_dates))
    assert ended.category is Category.NEVER_PLAYED


def test_single_season_show_still_gets_the_ongoing_check():
    f = run(
        facts(
            season_number=1,
            series_first_season=1,
            series_last_season=1,
            sonarr_season=sonarr_season(next_airing=NOW + timedelta(days=1)),
        )
    )
    assert f.tier is Tier.FIRST and f.reasons == ["ongoing"]


def test_popular_series_is_protected_by_imdb_scale_votes():
    f = run(facts(sonarr_series=sonarr_series(votes=250_000)))
    assert f.category is Category.PROTECTED and f.reasons == ["popular"]
    assert "250,000 votes" in f.explanation
    assert run(facts(sonarr_series=sonarr_series(votes=199_999))).category is Category.NEVER_PLAYED
    off = run(
        facts(sonarr_series=sonarr_series(votes=250_000)), policy(series_popular_min_votes=None)
    )
    assert off.category is Category.NEVER_PLAYED


def test_recently_added_from_sonarr_import_date_within_the_grace_period():
    recent = NOW - relativedelta(months=2)
    f = run(facts(sonarr_season=sonarr_season(earliest_file_added_at=recent)))
    assert f.category is Category.PROTECTED and f.reasons == ["recently_added"]
    assert f.date_added == recent and f.date_added_source == "sonarr"
    assert "3-month grace period" in f.explanation
    # Past the grace but inside the window (first season, 12 months): a candidate.
    past = run(
        facts(
            season_number=1,
            sonarr_season=sonarr_season(earliest_file_added_at=NOW - relativedelta(months=5)),
        )
    )
    assert past.category is Category.NEVER_PLAYED and past.window_months == 12


def test_date_added_falls_back_to_first_seen_when_files_were_not_observed():
    f = run(facts(sonarr_season=sonarr_season(files_observed=False, earliest_file_added_at=None)))
    assert f.date_added == LONG_AGO and f.date_added_source == "first_seen"
    unmanaged = run(facts(sonarr_series=None, sonarr_season=None))
    assert unmanaged.date_added_source == "first_seen" and "unmanaged" in unmanaged.flags


def test_exactly_on_the_cutoff_protects():
    on = run(facts(states=[watched("u1", CUTOFF)]))
    before = run(facts(states=[watched("u1", CUTOFF - timedelta(seconds=1))]))
    assert on.category is Category.PROTECTED and before.category is Category.REVIEW_CLEANUP


def test_never_played_and_inactive_explanations():
    never = run(facts())
    assert never.category is Category.NEVER_PLAYED and never.reasons == ["never_played"]
    assert "3 checked users" in never.explanation and "10 files, 20.0 GiB" in never.explanation
    inactive = run(facts(states=[watched("u2", LONG_AGO)]))
    assert inactive.reasons == ["inactive"] and "by user-u2" in inactive.explanation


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
    f = run(facts(season_number=0, users_failed=["u1"], states=[state("u2", is_favorite=True)]))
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
    assert "transcoded" not in tag_only.flags  # tagged but still monitored: nothing transcoded yet
    other = run(facts(sonarr_series=sonarr_series(tags=["needtranscode", "deletion"])))
    assert {"needtranscode", "deletion_tagged"} <= set(other.flags)


def test_id_mismatch_and_episode_count_mismatch_flags():
    folder = run(facts(sonarr_series=sonarr_series(matched_by="folder")))
    assert "id_mismatch" in folder.flags
    double = run(facts(episode_count=30, sonarr_season=sonarr_season(episode_file_count=41)))
    assert "episode_count_mismatch" in double.flags
    close = run(facts(episode_count=9))
    assert "episode_count_mismatch" not in close.flags


def test_users_excluded_flag():
    f = run(facts(), c=ctx(excluded_users=["u9"]))
    assert "users_excluded" in f.flags


# -- report helpers ------------------------------------------------------------------------------


def test_scrub_users_covers_both_sentence_forms():
    inactive = run(facts(states=[watched("u2", LONG_AGO)]))
    assert "user-u2" not in scrub_users(inactive).explanation
    assert scrub_users(inactive).latest_activity_user is None
    partway = run(facts(states=[watched("u1", LONG_AGO, episodes=4)]))
    assert "(a user: 4 of 10 episodes)" in scrub_users(partway).explanation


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
    assert csv_text.count("\n") == 4 and "user-u1" not in csv_text
    doc = to_json(ctx(), policy(), [a], include_users=True)
    assert '"kind": "seasons"' in doc and "user-u1" in doc
    lines = listing_lines([b], include_users=False, limit=5)
    assert lines[0].startswith("- Example S02 (2015)  [inner, large")
