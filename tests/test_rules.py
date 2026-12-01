"""The regression suite for the cleanup rules. Pure: no server, no database."""

from datetime import UTC, datetime, timedelta

import pytest
from dateutil.relativedelta import relativedelta

from jft.config import Policy
from jft.facts import (
    EvidenceContext,
    ExclusionFact,
    MovieFacts,
    RadarrFact,
    SourceFact,
    UserStateFact,
)
from jft.rules import Category, date_added, evaluate

NOW = datetime(2026, 11, 3, 12, 0, tzinfo=UTC)
CUTOFF = NOW - relativedelta(months=6)  # 2026-05-03 12:00
UHD_CUTOFF = NOW - relativedelta(months=3)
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


def state(user: str, **overrides) -> UserStateFact:
    base = dict(
        user_id=user,
        user_name=f"user-{user}",
        played=False,
        play_count=0,
        is_favorite=False,
        resume_ticks=0,
        last_played_at=None,
        observed_scan_id=1,
    )
    return UserStateFact(**{**base, **overrides})


def played(user: str, when: datetime, **overrides) -> UserStateFact:
    return state(user, played=True, play_count=1, last_played_at=when, **overrides)


def facts(**overrides) -> MovieFacts:
    base = dict(
        jellyfin_item_id="m1",
        title="Example",
        year=2019,
        date_created=LONG_AGO,
        first_seen_at=LONG_AGO,
        missing_since=None,
        library_names=["Movies"],
        sources=[SourceFact(path="/m/Example.mkv", size_bytes=19 * 1024**3, height=1080)],
        states=[],
        users_checked=USERS,
        users_failed=[],
        exclusions=[],
        radarr=[
            RadarrFact(
                instance="hd",
                has_file=True,
                file_added_at=LONG_AGO,
                added_at=LONG_AGO,
                file_size=1,
                resolution=1080,
                matched_by="tmdb",
            )
        ],
    )
    return MovieFacts(**{**base, **overrides})


# -- the regression list from docs/v0.1-plan.md ---------------------------------------------


def test_watched_yesterday_by_one_user_is_protected():
    f = evaluate(facts(states=[played("u1", NOW - timedelta(days=1))]), ctx(), policy())
    assert f.category is Category.PROTECTED and f.reasons == ["recent_activity"]
    assert "user-u1" in f.explanation


def test_old_favorite_is_protected():
    f = evaluate(facts(states=[played("u2", LONG_AGO, is_favorite=True)]), ctx(), policy())
    assert f.category is Category.PROTECTED and f.reasons == ["favorite"]


def test_added_two_months_ago_never_played_is_protected():
    recent = NOW - relativedelta(months=2)
    f = evaluate(
        facts(
            radarr=[
                RadarrFact(
                    instance="hd",
                    has_file=True,
                    file_added_at=recent,
                    added_at=recent,
                    file_size=1,
                    resolution=1080,
                    matched_by="tmdb",
                )
            ]
        ),
        ctx(),
        policy(),
    )
    assert f.category is Category.PROTECTED and f.reasons == ["recently_added"]
    assert f.date_added == recent and f.date_added_source == "radarr"


def test_added_two_years_ago_never_played_is_never_played():
    f = evaluate(facts(), ctx(), policy())
    assert f.category is Category.NEVER_PLAYED
    assert "3 checked users" in f.explanation and "19.0 GiB" in f.explanation


def test_undated_resume_position_is_protected():
    f = evaluate(facts(states=[state("u3", resume_ticks=5_000_000_000)]), ctx(), policy())
    assert f.category is Category.PROTECTED and f.reasons == ["in_progress"]


def test_resume_position_protects_only_while_its_play_is_inside_the_window():
    fresh = state("u3", resume_ticks=5_000_000_000, last_played_at=NOW - timedelta(days=30))
    assert evaluate(facts(states=[fresh]), ctx(), policy()).reasons == ["in_progress"]
    stale = state("u3", resume_ticks=5_000_000_000, last_played_at=NOW - relativedelta(months=14))
    f = evaluate(facts(states=[stale]), ctx(), policy())
    assert f.category is Category.REVIEW_CLEANUP and "stale_resume" in f.flags


def test_unwatched_addition_is_protected_only_for_the_grace_period():
    def added(months: int):
        when = NOW - relativedelta(months=months)
        return facts(
            radarr=[
                RadarrFact(
                    instance="hd",
                    has_file=True,
                    file_added_at=when,
                    added_at=when,
                    file_size=1,
                    resolution=1080,
                    matched_by="tmdb",
                )
            ]
        )

    inside = evaluate(added(2), ctx(), policy())
    assert inside.reasons == ["recently_added"] and "3-month grace period" in inside.explanation
    # Added 4 months ago: inside the 6-month inactivity window, past the 3-month grace.
    past = evaluate(added(4), ctx(), policy())
    assert past.category is Category.NEVER_PLAYED
    longer = evaluate(added(4), ctx(), policy(unwatched_grace_months=5))
    assert longer.reasons == ["recently_added"]


def test_exactly_on_the_cutoff_is_protected_one_second_earlier_is_not():
    on = evaluate(facts(states=[played("u1", CUTOFF)]), ctx(), policy())
    before = evaluate(facts(states=[played("u1", CUTOFF - timedelta(seconds=1))]), ctx(), policy())
    assert on.category is Category.PROTECTED
    assert before.category is Category.REVIEW_CLEANUP and before.reasons == ["inactive"]
    assert before.cutoff == CUTOFF


@pytest.mark.parametrize(
    ("eval_time", "expected_cutoff"),
    [
        (datetime(2026, 8, 31, tzinfo=UTC), datetime(2026, 2, 28, tzinfo=UTC)),  # non-leap
        (datetime(2028, 8, 31, tzinfo=UTC), datetime(2028, 2, 29, tzinfo=UTC)),  # leap year
        (datetime(2026, 3, 31, tzinfo=UTC), datetime(2025, 9, 30, tzinfo=UTC)),  # month end
    ],
)
def test_calendar_month_cutoff_handles_month_ends(eval_time, expected_cutoff):
    f = evaluate(facts(), ctx(eval_time=eval_time, scan_fetched_at=eval_time), policy())
    assert f.cutoff == expected_cutoff


def test_play_count_without_a_date_is_insufficient_data():
    f = evaluate(facts(states=[state("u1", played=True, play_count=3)]), ctx(), policy())
    assert f.category is Category.INSUFFICIENT_DATA
    assert "playback_without_date" in f.reasons


def test_failed_user_request_is_insufficient_data_never_cleanup():
    f = evaluate(
        facts(states=[played("u1", LONG_AGO)], users_checked=["u1", "u2"], users_failed=["u3"]),
        ctx(),
        policy(),
    )
    assert f.category is Category.INSUFFICIENT_DATA and "coverage_failed" in f.reasons


def test_expired_snooze_no_longer_protects():
    expired = ExclusionFact(
        kind="snooze", reason="later", created_at=LONG_AGO, expires_at=NOW - timedelta(days=1)
    )
    live = ExclusionFact(
        kind="snooze", reason="later", created_at=LONG_AGO, expires_at=NOW + timedelta(days=1)
    )
    assert evaluate(facts(exclusions=[expired]), ctx(), policy()).category is Category.NEVER_PLAYED
    f = evaluate(facts(exclusions=[live]), ctx(), policy())
    assert f.category is Category.PROTECTED and f.reasons == ["snooze"]


def test_keep_rule_beats_everything():
    keep = ExclusionFact(
        kind="keep", reason="family favourite", created_at=LONG_AGO, expires_at=None
    )
    f = evaluate(facts(exclusions=[keep], states=[played("u1", LONG_AGO)]), ctx(), policy())
    assert f.category is Category.PROTECTED and f.reasons == ["keep"]
    assert "family favourite" in f.explanation


def test_excluded_user_is_flagged_not_dropped_silently():
    f = evaluate(facts(), ctx(excluded_users=["u9"]), policy())
    assert "users_excluded" in f.flags


# -- rules added from setup-notes -----------------------------------------------------------


def test_uhd_gets_the_shorter_window():
    four_months_ago = NOW - relativedelta(months=4)
    uhd = facts(
        sources=[SourceFact(path="/m/x.mkv", size_bytes=60 * 1024**3, height=2160)],
        states=[played("u1", four_months_ago)],
    )
    hd = facts(states=[played("u1", four_months_ago)])
    f_uhd, f_hd = evaluate(uhd, ctx(), policy()), evaluate(hd, ctx(), policy())
    assert f_hd.category is Category.PROTECTED  # inside 6 months
    assert f_uhd.category is Category.REVIEW_CLEANUP  # outside 3 months
    assert f_uhd.is_uhd and f_uhd.window_months == 3 and f_uhd.cutoff == UHD_CUTOFF
    assert "uhd" in f_uhd.flags


def test_uhd_detected_from_radarr_resolution_too():
    f = evaluate(
        facts(
            radarr=[
                RadarrFact(
                    instance="4k",
                    has_file=True,
                    file_added_at=LONG_AGO,
                    added_at=LONG_AGO,
                    file_size=1,
                    resolution=2160,
                    matched_by="tmdb",
                )
            ]
        ),
        ctx(),
        policy(),
    )
    assert f.is_uhd


def test_multi_version_and_id_mismatch_are_flags_only():
    two = facts(
        sources=[
            SourceFact(path="/a.mkv", size_bytes=1, height=1080),
            SourceFact(path="/b.mkv", size_bytes=2, height=1080),
        ],
        radarr=[
            RadarrFact(
                instance="hd",
                has_file=True,
                file_added_at=LONG_AGO,
                added_at=LONG_AGO,
                file_size=1,
                resolution=1080,
                matched_by="filename",
            )
        ],
    )
    f = evaluate(two, ctx(), policy())
    assert f.category is Category.NEVER_PLAYED
    assert {"multi_version", "id_mismatch"} <= set(f.flags)
    assert f.size_bytes == 3


def test_unmanaged_when_no_radarr_row_and_date_falls_back_to_first_seen():
    f = evaluate(facts(radarr=[]), ctx(), policy())
    assert "unmanaged" in f.flags
    assert f.date_added == LONG_AGO and f.date_added_source == "first_seen"


def test_jellyfin_date_created_is_never_used_as_the_added_date():
    """DateCreated two years earlier than Radarr's import must not make a title look old."""
    recent = NOW - relativedelta(months=1)
    f = evaluate(
        facts(
            date_created=LONG_AGO,
            radarr=[
                RadarrFact(
                    instance="hd",
                    has_file=True,
                    file_added_at=recent,
                    added_at=recent,
                    file_size=1,
                    resolution=1080,
                    matched_by="tmdb",
                )
            ],
        ),
        ctx(),
        policy(),
    )
    assert f.category is Category.PROTECTED and f.reasons == ["recently_added"]
    assert "date_created_earlier" in f.flags


def test_date_added_prefers_earliest_radarr_file_date():
    a = RadarrFact(
        instance="hd",
        has_file=True,
        file_added_at=NOW - relativedelta(months=8),
        added_at=None,
        file_size=1,
        resolution=1080,
        matched_by="tmdb",
    )
    b = RadarrFact(
        instance="4k",
        has_file=True,
        file_added_at=NOW - relativedelta(months=1),
        added_at=None,
        file_size=1,
        resolution=2160,
        matched_by="tmdb",
    )
    assert date_added(facts(radarr=[a, b])) == (a.file_added_at, "radarr")


# -- doubt ----------------------------------------------------------------------------------


def test_stale_scan_is_insufficient_data():
    f = evaluate(facts(), ctx(scan_fetched_at=NOW - timedelta(hours=49)), policy())
    assert f.category is Category.INSUFFICIENT_DATA and f.reasons == ["scan_stale"]


def test_no_scan_at_all():
    f = evaluate(facts(), ctx(scan_id=None, scan_fetched_at=None), policy())
    assert f.reasons == ["no_scan"]


def test_missing_from_server_is_insufficient_data():
    f = evaluate(facts(missing_since=NOW - timedelta(days=2)), ctx(), policy())
    assert f.category is Category.INSUFFICIENT_DATA and "missing_from_server" in f.reasons


def test_nobody_checked_is_insufficient_data():
    f = evaluate(facts(users_checked=[]), ctx(), policy())
    assert "no_users_checked" in f.reasons


def test_protections_can_be_switched_off_in_policy():
    fav = facts(states=[state("u1", is_favorite=True)])
    assert evaluate(fav, ctx(), policy(protect_favorites=False)).category is Category.NEVER_PLAYED
    resume = facts(states=[state("u1", resume_ticks=10)])
    assert (
        evaluate(resume, ctx(), policy(protect_in_progress=False)).category is Category.NEVER_PLAYED
    )


def test_review_cleanup_explanation_is_checkable():
    f = evaluate(facts(states=[played("u2", LONG_AGO)]), ctx(), policy())
    assert f.category is Category.REVIEW_CLEANUP
    assert f.explanation == (
        "No recorded playback since 2026-05-03 among 3 checked users. "
        "Last played 2023-06-14 by user-u2. Added 2023-06-14 (radarr). 19.0 GiB."
    )


# -- Milestone 4: Radarr keep tag and popularity ------------------------------------------


def radarr(**overrides) -> RadarrFact:
    base = dict(
        instance="hd",
        has_file=True,
        file_added_at=LONG_AGO,
        added_at=LONG_AGO,
        file_size=1,
        resolution=1080,
        matched_by="tmdb",
    )
    return RadarrFact(**{**base, **overrides})


def test_radarr_keep_tag_protects_like_a_keep_rule():
    f = evaluate(
        facts(radarr=[radarr(tags=["keep"])], states=[played("u1", LONG_AGO)]), ctx(), policy()
    )
    assert f.category is Category.PROTECTED and f.reasons == ["radarr_keep_tag"]
    assert "'keep' tag in Radarr" in f.explanation
    assert f.radarr_tags == ["keep"]


def test_keep_tag_name_comes_from_policy():
    f = evaluate(
        facts(radarr=[radarr(tags=["behalten"])]), ctx(), policy(radarr_keep_tag="behalten")
    )
    assert f.reasons == ["radarr_keep_tag"]
    assert (
        evaluate(
            facts(radarr=[radarr(tags=["keep"])]), ctx(), policy(radarr_keep_tag="behalten")
        ).category
        is Category.NEVER_PLAYED
    )


def test_toolkit_keep_rule_is_reported_before_the_radarr_tag():
    keep = ExclusionFact(kind="keep", reason=None, created_at=LONG_AGO, expires_at=None)
    f = evaluate(facts(exclusions=[keep], radarr=[radarr(tags=["keep"])]), ctx(), policy())
    assert f.reasons == ["keep"]


def test_popular_by_votes_protects_an_unwatched_movie():
    f = evaluate(facts(radarr=[radarr(tmdb_votes=12_400, popularity=3.0)]), ctx(), policy())
    assert f.category is Category.PROTECTED and f.reasons == ["popular"]
    assert f.explanation == "Protected: popular (TMDB 12,400 votes, popularity 3)."
    assert f.tmdb_votes == 12_400


def test_popular_by_popularity_score_alone():
    f = evaluate(facts(radarr=[radarr(tmdb_votes=10, popularity=71.2)]), ctx(), policy())
    assert f.reasons == ["popular"]


def test_obscure_movie_is_not_protected():
    f = evaluate(facts(radarr=[radarr(tmdb_votes=120, popularity=2.5)]), ctx(), policy())
    assert f.category is Category.NEVER_PLAYED


def test_popularity_thresholds_are_policy_and_null_disables():
    rows = [radarr(tmdb_votes=6000, popularity=10.0)]
    assert evaluate(facts(radarr=rows), ctx(), policy()).reasons == ["popular"]
    assert (
        evaluate(facts(radarr=rows), ctx(), policy(popular_min_votes=10_000)).category
        is Category.NEVER_PLAYED
    )
    assert (
        evaluate(facts(radarr=rows), ctx(), policy(popular_min_votes=None)).category
        is Category.NEVER_PLAYED
    )
    assert evaluate(
        facts(radarr=rows), ctx(), policy(popular_min_votes=None, popular_min_popularity=5)
    ).reasons == ["popular"]


def test_protect_popular_false_switches_the_rule_off_whatever_the_thresholds():
    rows = [radarr(tmdb_votes=2_000_000, popularity=900.0)]
    assert evaluate(facts(radarr=rows), ctx(), policy()).reasons == ["popular"]
    off = evaluate(facts(radarr=rows), ctx(), policy(protect_popular=False))
    assert off.category is Category.NEVER_PLAYED and off.tmdb_votes == 2_000_000


def test_a_named_users_completed_movie_is_kept_however_long_ago():
    old = [played("u1", LONG_AGO)]
    assert evaluate(facts(states=old), ctx(), policy()).category is Category.REVIEW_CLEANUP
    kept = evaluate(facts(states=old), ctx(), policy(protect_watched_users=["USER-u1"]))
    assert kept.category is Category.PROTECTED and kept.reasons == ["watched_keep"]
    assert "user-u1" not in kept.explanation  # the sentence names nobody
    by_id = evaluate(facts(states=old), ctx(), policy(protect_watched_users=["u1"]))
    assert by_id.reasons == ["watched_keep"]
    other = evaluate(facts(states=old), ctx(), policy(protect_watched_users=["user-u2"]))
    assert other.category is Category.REVIEW_CLEANUP  # someone else watched it
    # Only completely watched: a resume position alone does not count for this list.
    paused = [state("u1", resume_ticks=9_000, last_played_at=LONG_AGO)]
    part = evaluate(facts(states=paused), ctx(), policy(protect_watched_users=["user-u1"]))
    assert part.reasons != ["watched_keep"]


def test_a_named_users_unfinished_movie_is_kept_with_no_time_limit():
    paused = [state("u1", resume_ticks=9_000, last_played_at=LONG_AGO)]
    stale = evaluate(facts(states=paused), ctx(), policy())
    assert stale.category is Category.REVIEW_CLEANUP and "stale_resume" in stale.flags
    kept = evaluate(
        facts(states=paused), ctx(), policy(protect_partially_watched_users=["user-u1"])
    )
    assert kept.category is Category.PROTECTED and kept.reasons == ["partial_keep"]
    # Finished titles belong to the other list, not this one.
    done = evaluate(
        facts(states=[played("u1", LONG_AGO)]),
        ctx(),
        policy(protect_partially_watched_users=["user-u1"]),
    )
    assert done.category is Category.REVIEW_CLEANUP


def test_history_rules_sit_after_keep_and_doubt():
    old = [played("u1", LONG_AGO)]
    doubted = evaluate(
        facts(states=old, users_failed=["u3"]), ctx(), policy(protect_watched_users=["user-u1"])
    )
    assert doubted.category is Category.INSUFFICIENT_DATA


def test_popular_comes_after_favorite_and_before_recently_added():
    recent = NOW - relativedelta(months=1)
    rows = [radarr(tmdb_votes=50_000, file_added_at=recent)]
    assert evaluate(facts(radarr=rows), ctx(), policy()).reasons == ["popular"]
    assert evaluate(
        facts(radarr=rows, states=[state("u1", is_favorite=True)]), ctx(), policy()
    ).reasons == ["favorite"]


def test_popularity_takes_the_highest_across_instances():
    rows = [
        radarr(tmdb_votes=100, popularity=1.0),
        radarr(instance="4k", tmdb_votes=9000, popularity=2.0),
    ]
    f = evaluate(facts(radarr=rows), ctx(), policy())
    assert f.tmdb_votes == 9000 and f.reasons == ["popular"]


def test_doubt_still_beats_popularity():
    f = evaluate(facts(radarr=[radarr(tmdb_votes=50_000)], users_failed=["u3"]), ctx(), policy())
    assert f.category is Category.INSUFFICIENT_DATA
