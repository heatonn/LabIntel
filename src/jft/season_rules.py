"""The season rules: pure functions from season facts to findings (V0.2 M3).

Same shape as `jft.rules`: doubt first, then every protection, then activity; the first
hit decides; flags ride along and never change the category. The differences are the
owner's rulings for TV (decision 0009):

- A user's engagement with a season counts only from `season_min_episodes_played` played
  episodes (or all of a shorter season). Fewer is *sampling*: it protects nothing.
- Three tiers. The first season gets `first_season_inactivity_months`; the last season is
  protected while it is still airing or aired within `last_season_recent_air_months`;
  everything else (and a last season that finished long ago) gets `inactivity_months`.
- Specials (season 0) are never candidates.
- Popularity is the series' IMDb-scale vote count from Sonarr.
- A `large` flag marks seasons over `large_season_gib`: transcode candidates, not deletion
  candidates, when the rules protect them.
"""

from datetime import datetime, timedelta
from enum import StrEnum

from dateutil.relativedelta import relativedelta
from pydantic import BaseModel, Field

from jft.config import Policy
from jft.facts import EvidenceContext
from jft.rules import GIB, Category
from jft.season_facts import SeasonFacts, SeasonUserStateFact


class Tier(StrEnum):
    SPECIALS = "specials"
    FIRST = "first"
    INNER = "inner"
    LAST = "last"


class SeasonFinding(BaseModel):
    series_jellyfin_id: str | None
    series_title: str
    year: int | None
    season_number: int | None
    season_jellyfin_id: str | None
    sonarr_id: int | None  # the series in Sonarr; what `jft mark` acts on
    tier: Tier
    category: Category
    reasons: list[str]
    flags: list[str] = Field(default_factory=list)
    explanation: str
    window_months: int
    cutoff: datetime
    date_added: datetime | None
    date_added_source: str
    latest_activity: datetime | None  # latest play by a user who counts as engaged
    latest_activity_user: str | None
    users_checked: int
    users_engaged: int  # users at or above the episode threshold
    users_sampled: int  # users below it with some playback
    episode_count: int  # Jellyfin episodes
    file_count: int  # Sonarr files
    size_bytes: int  # Sonarr's size on disk; 0 when unknown
    votes: int | None = None
    sonarr_tags: list[str] = Field(default_factory=list)
    monitored: bool | None = None  # Sonarr's season flag; None without Sonarr

    @property
    def label(self) -> str:
        num = f"S{self.season_number:02d}" if self.season_number is not None else "S??"
        return f"{self.series_title} {num}"


def tier_of(facts: SeasonFacts) -> Tier:
    num = facts.season_number
    if num == 0:
        return Tier.SPECIALS
    if num is not None and num == facts.series_first_season:
        return Tier.FIRST
    if num is not None and num == facts.series_last_season:
        return Tier.LAST
    return Tier.INNER


def engagement_threshold(facts: SeasonFacts, policy: Policy) -> int:
    """Episodes a user must have played for the season to count as played by them: the
    policy number, or every episode of a shorter season."""
    total = facts.episode_count or (
        facts.sonarr_season.episode_file_count if facts.sonarr_season else 0
    )
    return max(1, min(policy.season_min_episodes_played, total)) if total else 1


def engaged(st: SeasonUserStateFact, threshold: int) -> bool:
    return st.episodes_played >= threshold


def date_added(facts: SeasonFacts) -> tuple[datetime | None, str]:
    """Sonarr's earliest file import for the season if observed; else first seen."""
    se = facts.sonarr_season
    if se and se.files_observed and se.earliest_file_added_at:
        return se.earliest_file_added_at, "sonarr"
    return facts.first_seen_at, "first_seen"


def is_ongoing(facts: SeasonFacts, policy: Policy, now: datetime) -> tuple[bool, str]:
    """A last season people may still be keeping up with: an episode still to air, one that
    aired recently, or (safe direction) a continuing show with no airing dates at all."""
    num = facts.season_number
    if num is None or num == 0 or num != facts.series_last_season:
        return False, ""  # a single-season show is both first and last: still checked
    recent = now - relativedelta(months=policy.last_season_recent_air_months)
    se = facts.sonarr_season
    if se and se.next_airing is not None:
        return True, f"an episode airs {se.next_airing.date().isoformat()}"
    aired = [d for d in ((se.previous_airing if se else None), facts.latest_premiere) if d]
    if aired and max(aired) >= recent:
        return True, f"latest episode aired {max(aired).date().isoformat()}"
    ss = facts.sonarr_series
    if ss and not ss.ended and not aired:
        return True, "the show is continuing and no airing dates are known"
    return False, ""


def _fmt(d: datetime | None) -> str:
    return d.date().isoformat() if d else "unknown"


def evaluate_season(facts: SeasonFacts, ctx: EvidenceContext, policy: Policy) -> SeasonFinding:
    now = ctx.eval_time
    tier = tier_of(facts)
    window = (
        policy.first_season_inactivity_months if tier is Tier.FIRST else policy.inactivity_months
    )
    cutoff = now - relativedelta(months=window)
    added, added_source = date_added(facts)
    threshold = engagement_threshold(facts, policy)
    engaged_users = [st for st in facts.states if engaged(st, threshold)]
    sampled_users = [
        st
        for st in facts.states
        if not engaged(st, threshold) and (st.episodes_played or st.episodes_in_progress)
    ]
    best: SeasonUserStateFact | None = None
    for st in engaged_users:
        if st.last_played_at and (best is None or st.last_played_at > best.last_played_at):
            best = st
    last_at, last_by = (best.last_played_at, best.user_name) if best else (None, None)
    ss, se = facts.sonarr_series, facts.sonarr_season
    size = se.size_on_disk if se else 0
    files = se.episode_file_count if se else 0
    tags = sorted(ss.tags) if ss else []
    checked = len(facts.users_checked)

    flags: list[str] = []
    if policy.large_season_gib is not None and size >= policy.large_season_gib * GIB:
        flags.append("large")
    if ss is None:
        flags.append("unmanaged")
    elif ss.matched_by == "folder":
        flags.append("id_mismatch")
    # Unmonitoring is the owner's mechanism for every disposition; the series tag says which.
    # A transcoded* tag with the season (or the whole series) unmonitored means transcoded.
    season_off = se is not None and not se.monitored
    series_off = ss is not None and not ss.monitored
    if season_off:
        flags.append("unmonitored")
    if (season_off or series_off) and any(t in policy.sonarr_transcoded_tags for t in tags):
        flags.append("transcoded")
    if ss is not None and policy.sonarr_need_transcode_tag in tags:
        flags.append("needtranscode")
    if ss is not None and policy.sonarr_deletion_tag in tags:
        flags.append("deletion_tagged")
    if se is not None and facts.episode_count and files:
        # Jellyfin counts one item per file; Sonarr counts episodes, so double-episode files
        # (SpongeBob) differ by design. Informational only.
        if abs(files - facts.episode_count) > max(2, 0.1 * max(files, facts.episode_count)):
            flags.append("episode_count_mismatch")
    if sampled_users:
        flags.append("sampled")
    if ctx.excluded_users:
        flags.append("users_excluded")

    def finding(category: Category, reasons: list[str], explanation: str) -> SeasonFinding:
        return SeasonFinding(
            series_jellyfin_id=facts.series_jellyfin_id,
            series_title=facts.series_title,
            year=facts.year,
            season_number=facts.season_number,
            season_jellyfin_id=facts.season_jellyfin_id,
            sonarr_id=ss.sonarr_id if ss else None,
            tier=tier,
            category=category,
            reasons=reasons,
            flags=flags,
            explanation=explanation,
            window_months=window,
            cutoff=cutoff,
            date_added=added,
            date_added_source=added_source,
            latest_activity=last_at,
            latest_activity_user=last_by,
            users_checked=checked,
            users_engaged=len(engaged_users),
            users_sampled=len(sampled_users),
            episode_count=facts.episode_count,
            file_count=files,
            size_bytes=size,
            votes=ss.votes if ss else None,
            sonarr_tags=tags,
            monitored=se.monitored if se else None,
        )

    # 1. Doubt.
    doubts: list[str] = []
    if ctx.scan_id is None or ctx.scan_fetched_at is None:
        doubts.append("no_scan")
    elif now - ctx.scan_fetched_at > timedelta(hours=policy.max_evidence_age_hours):
        doubts.append("scan_stale")
    if facts.series_missing_since is not None or facts.season_missing_since is not None:
        doubts.append("missing_from_server")
    if facts.season_number is None:
        doubts.append("no_season_number")
    if facts.users_failed:
        doubts.append("coverage_failed")
    if checked == 0 and "no_scan" not in doubts:
        doubts.append("no_users_checked")
    if se is not None and se.episode_file_count == 0:
        doubts.append("no_files")  # Sonarr has nothing on disk for it: nothing to clean
    elif se is None and facts.episode_count == 0:
        doubts.append("no_episodes")
    if se is not None and se.episode_file_count > 0 and facts.episode_count == 0:
        doubts.append("not_in_jellyfin")  # files on disk Jellyfin has not indexed
    if any(st.undated_plays for st in facts.states):
        doubts.append("playback_without_date")
    if doubts:
        return finding(
            Category.INSUFFICIENT_DATA,
            doubts,
            f"Not enough evidence ({', '.join(doubts)}); {checked} users checked"
            + (f", {len(facts.users_failed)} failed" if facts.users_failed else "")
            + ".",
        )

    # 2. Specials are never candidates.
    if tier is Tier.SPECIALS:
        return finding(
            Category.PROTECTED, ["specials"], "Protected: specials are never candidates."
        )

    # 3. Keep / snooze: a toolkit rule on the season, or the keep tag on the series in Sonarr.
    active = [ex for ex in facts.exclusions if ex.expires_at is None or ex.expires_at > now]
    if active:
        ex = active[0]
        kind = "keep rule" if ex.kind == "keep" else f"snoozed until {_fmt(ex.expires_at)}"
        why = f" ({ex.reason})" if ex.reason else ""
        return finding(Category.PROTECTED, [ex.kind], f"Protected by {kind}{why}.")
    if ss is not None and policy.sonarr_keep_tag in tags:
        return finding(
            Category.PROTECTED,
            ["sonarr_keep_tag"],
            f"Protected by the {policy.sonarr_keep_tag!r} tag on the series in Sonarr.",
        )

    # 4. Favourite (the series; Jellyfin has no season favourite). A fan protects the seasons
    # they have watched or are partway through, and the one they would start next; not the
    # whole run (decision 0015: 726 GiB of favourite-protected seasons nobody had opened).
    if policy.protect_favorites:
        fans = [st for st in facts.states if st.is_favorite]
        keeping = [
            st
            for st in fans
            if engaged(st, threshold) or st.episodes_in_progress or st.is_next_for_user
        ]
        if keeping:
            return finding(
                Category.PROTECTED,
                ["favorite"],
                f"Protected: favorited by {len(keeping)} user(s) who watched it or are up to it.",
            )
        if fans:
            flags.append("favorited")  # a fan exists but has not reached this season

    # 5. In progress: a resume position in the season whose last play is inside the window
    # (or undated), or an engaged user partway through (decision 0015 for the staleness).
    if policy.protect_in_progress:
        resuming = [
            st
            for st in facts.states
            if st.episodes_in_progress
            and (st.last_played_at is None or st.last_played_at >= cutoff)
        ]
        if resuming:
            return finding(
                Category.PROTECTED,
                ["in_progress"],
                f"Protected: {len(resuming)} user(s) have a resume position in this season.",
            )
        if any(st.episodes_in_progress for st in facts.states):
            flags.append("stale_resume")
        # An engaged user partway through keeps the season whatever the date: "someone
        # slowly working through a show keeps the season they are on" (owner, 0009).
        partway = [st for st in engaged_users if st.episodes_played < facts.episode_count]
        if partway:
            st = partway[0]
            return finding(
                Category.PROTECTED,
                ["in_progress"],
                f"Protected: {len(partway)} user(s) are partway through "
                f"({st.user_name}: {st.episodes_played} of {facts.episode_count} episodes).",
            )

    # 6. Ongoing: the last season while people may still be keeping up with it.
    ongoing, why = is_ongoing(facts, policy, now)
    if ongoing:
        return finding(Category.PROTECTED, ["ongoing"], f"Protected: last season, {why}.")

    # 7. Popular online (series votes via Sonarr).
    if (
        ss is not None
        and policy.series_popular_min_votes is not None
        and ss.votes is not None
        and ss.votes >= policy.series_popular_min_votes
    ):
        return finding(
            Category.PROTECTED, ["popular"], f"Protected: popular series ({ss.votes:,} votes)."
        )

    # 8. Recently added: the grace period for additions nobody has watched (decision 0015).
    grace = now - relativedelta(months=policy.unwatched_grace_months)
    if added is not None and added >= grace:
        return finding(
            Category.PROTECTED,
            ["recently_added"],
            f"Protected: added {_fmt(added)} ({added_source}), inside the "
            f"{policy.unwatched_grace_months}-month grace period.",
        )

    # 9. Recent activity by an engaged user.
    if last_at is not None and last_at >= cutoff:
        return finding(
            Category.PROTECTED,
            ["recent_activity"],
            f"Protected: last played {_fmt(last_at)} by {last_by} "
            f"({best.episodes_played} episodes), inside the {window}-month {tier.value}-season "
            "window.",
        )

    # 10. Never played, or only sampled.
    gib = size / GIB
    tail = f"Added {_fmt(added)} ({added_source}). {files} files, {gib:.1f} GiB."
    if not engaged_users:
        if sampled_users:
            return finding(
                Category.NEVER_PLAYED,
                ["sampled_only"],
                f"Only sampled: {len(sampled_users)} user(s) played fewer than {threshold} "
                f"episodes; none of {checked} checked users watched the season. {tail}",
            )
        return finding(
            Category.NEVER_PLAYED,
            ["never_played"],
            f"No recorded playback by any of {checked} checked users. {tail}",
        )

    # 11. Everything else: watched, but not since the cutoff.
    return finding(
        Category.REVIEW_CLEANUP,
        ["inactive"],
        f"No playback since {_fmt(cutoff)} among {checked} checked users. Last played "
        f"{_fmt(last_at)} by {last_by}; {len(engaged_users)} user(s) watched it. {tail}",
    )


def evaluate_seasons(
    facts: list[SeasonFacts], ctx: EvidenceContext, policy: Policy
) -> list[SeasonFinding]:
    return [evaluate_season(f, ctx, policy) for f in facts]
