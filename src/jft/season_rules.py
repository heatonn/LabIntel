"""The season rules: pure functions from season facts to findings.

Same shape as `jft.rules`: doubt first, then the protections, then the verdict; the first
hit decides; flags ride along and never change the category.

Revised 24 November 2026 (decision 0016), after the owner asked the server's users: **a
season is kept only while someone is actively watching it.** The show is judged as a unit:

- Nobody actively watching any season: every season, the first and the specials included,
  is a candidate at once.
- Someone actively watching season N: seasons N and later (and specials) are kept; seasons
  before N, which the watchers are past, are candidates.
- Whole-show holds come first: a keep rule or the Sonarr `keep` tag, the grace period after
  the show's newest download, and popularity if the policy switches it on.

"Actively watching" is decided in `season_facts` (`SeasonUserStateFact.is_active`): a play
inside `inactivity_months` with at least `active_min_episodes_played` episodes played, or a
resume position. "Watched" (history, for never-played versus review-cleanup) still needs
`season_min_episodes_played`; fewer is sampling. Tiers no longer change the window; they
stay on the finding for the report.
"""

from datetime import datetime, timedelta
from enum import StrEnum

from dateutil.relativedelta import relativedelta
from pydantic import BaseModel, Field

from jft.config import Policy
from jft.facts import EvidenceContext, is_named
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
    latest_activity: datetime | None  # latest play by a user who watched the season
    latest_activity_user: str | None
    users_checked: int
    users_engaged: int  # users at or above the episode threshold (history)
    users_sampled: int  # users below it with some playback
    users_active: int  # users actively watching this season (decision 0016)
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
    """Episodes a user must have played for the season to count as watched by them: the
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


def _fmt(d: datetime | None) -> str:
    return d.date().isoformat() if d else "unknown"


def evaluate_season(facts: SeasonFacts, ctx: EvidenceContext, policy: Policy) -> SeasonFinding:
    now = ctx.eval_time
    tier = tier_of(facts)
    window = policy.inactivity_months
    cutoff = now - relativedelta(months=window)
    added, added_source = date_added(facts)
    threshold = engagement_threshold(facts, policy)
    engaged_users = [st for st in facts.states if engaged(st, threshold)]
    sampled_users = [
        st
        for st in facts.states
        if not engaged(st, threshold) and (st.episodes_played or st.episodes_in_progress)
    ]
    active_users = [st for st in facts.states if st.is_active]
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
    num = facts.season_number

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
    if any(st.is_favorite for st in facts.states):
        flags.append("favorited")  # informational: favourites no longer keep a season (0016)
    if any(st.episodes_in_progress and not st.is_active for st in facts.states):
        flags.append("stale_resume")
    if ctx.excluded_users:
        flags.append("users_excluded")

    def finding(category: Category, reasons: list[str], explanation: str) -> SeasonFinding:
        return SeasonFinding(
            series_jellyfin_id=facts.series_jellyfin_id,
            series_title=facts.series_title,
            year=facts.year,
            season_number=num,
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
            users_active=len(active_users),
            episode_count=facts.episode_count,
            file_count=files,
            size_bytes=size,
            votes=ss.votes if ss else None,
            sonarr_tags=tags,
            monitored=se.monitored if se else None,
        )

    # 1. Doubt. Any of these and nothing below may be trusted.
    doubts: list[str] = []
    if ctx.scan_id is None or ctx.scan_fetched_at is None:
        doubts.append("no_scan")
    elif now - ctx.scan_fetched_at > timedelta(hours=policy.max_evidence_age_hours):
        doubts.append("scan_stale")
    if facts.series_missing_since is not None or facts.season_missing_since is not None:
        doubts.append("missing_from_server")
    if num is None:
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

    # 2. Keep / snooze: a toolkit rule on the season, or the keep tag on the series in Sonarr.
    exclusions = [ex for ex in facts.exclusions if ex.expires_at is None or ex.expires_at > now]
    if exclusions:
        ex = exclusions[0]
        kind = "keep rule" if ex.kind == "keep" else f"snoozed until {_fmt(ex.expires_at)}"
        why = f" ({ex.reason})" if ex.reason else ""
        return finding(Category.PROTECTED, [ex.kind], f"Protected by {kind}{why}.")
    if ss is not None and policy.sonarr_keep_tag in tags:
        return finding(
            Category.PROTECTED,
            ["sonarr_keep_tag"],
            f"Protected by the {policy.sonarr_keep_tag!r} tag on the series in Sonarr.",
        )

    # 2b. On the watchlist of a user the policy names: the series, this season, or one of
    # its episodes (decision 0019). A watchlisted series holds every season.
    if facts.watchlisted_by:
        return finding(
            Category.PROTECTED,
            ["watchlist"],
            f"Protected: on the watchlist of {len(facts.watchlisted_by)} user(s) the policy names.",
        )

    # 2c. Watch history of the users the policy names (decision 0020). Completely watched:
    # every episode of this season. Partly watched: some play or a resume position, not all.
    total = facts.episode_count
    finished = [
        st
        for st in facts.states
        if total
        and st.episodes_played >= total
        and is_named(policy.protect_watched_users, st.user_id, st.user_name)
    ]
    if finished:
        return finding(
            Category.PROTECTED,
            ["watched_keep"],
            f"Protected: watched completely by {len(finished)} user(s) whose history the "
            "policy keeps.",
        )
    # "Started" needs the same episode threshold as "watched" (owner, 29 Nov 2026): one
    # episode tried months ago is not watching; a season worth keeping on less than that
    # goes on the watchlist instead.
    started = [
        st
        for st in facts.states
        if threshold <= st.episodes_played < total
        and is_named(policy.protect_partially_watched_users, st.user_id, st.user_name)
    ]
    if started:
        return finding(
            Category.PROTECTED,
            ["partial_keep"],
            f"Protected: partly watched by {len(started)} user(s) whose unfinished titles the "
            "policy keeps.",
        )

    # 3. The show's newest download is inside the grace period: hold the whole show, so a
    # request nobody has opened yet gets its chance and the show never goes in pieces.
    grace = now - relativedelta(months=policy.unwatched_grace_months)
    newest = facts.series_latest_added
    if newest is not None and newest >= grace:
        return finding(
            Category.PROTECTED,
            ["recently_added"],
            f"Protected: the show's newest season arrived {_fmt(newest)}, inside the "
            f"{policy.unwatched_grace_months}-month grace period.",
        )

    # 4. Popular online, if the policy switches it on (off by default since 0016, and off
    # for everything with protect_popular false).
    if (
        policy.protect_popular
        and ss is not None
        and policy.series_popular_min_votes is not None
        and ss.votes is not None
        and ss.votes >= policy.series_popular_min_votes
    ):
        return finding(
            Category.PROTECTED, ["popular"], f"Protected: popular series ({ss.votes:,} votes)."
        )

    # 5. Who is actively watching the show, and where. Each watcher keeps the season they
    # are on and the next `seasons_kept_ahead`; Jellyseerr re-requests the one after as they
    # finish. Everything before the earliest watcher, and everything further ahead, goes.
    active = facts.series_active_seasons
    numbered = [n for n in active if n > 0]
    frontier = min(numbered, default=None)
    ahead = policy.seasons_kept_ahead
    if num in active and num != 0:
        st = max(
            active_users,
            key=lambda s: s.last_played_at or datetime.min.replace(tzinfo=now.tzinfo),
        )
        when = f" (last played {_fmt(st.last_played_at)} by {st.user_name})" if active_users else ""
        return finding(
            Category.PROTECTED,
            ["watching"],
            f"Protected: {len(active_users)} user(s) actively watching this season{when}.",
        )
    if num == 0 and active:
        return finding(
            Category.PROTECTED,
            ["show_watched"],
            "Protected: specials of a show someone is watching.",
        )
    if policy.keep_whole_show_when_watched and numbered:
        return finding(
            Category.PROTECTED,
            ["show_watched"],
            f"Protected: someone is actively watching S{frontier:02d}; the whole show is kept "
            "(keep_whole_show_when_watched).",
        )
    keeper = next((a for a in numbered if a < num <= a + ahead), None) if num else None
    if keeper is not None:
        return finding(
            Category.PROTECTED,
            ["show_watched"],
            f"Protected: someone is actively watching S{keeper:02d}; this is one of the "
            f"{ahead} season(s) kept ahead of them.",
        )

    # 6. Candidates. The category says whether anyone ever watched the season; the reason
    # says why the show, or this part of it, is going.
    gib = size / GIB
    tail = f"Added {_fmt(added)} ({added_source}). {files} files, {gib:.1f} GiB."
    behind = frontier is not None and num < frontier  # watchers exist, all past this season
    beyond = frontier is not None and not behind  # further ahead than any watcher needs
    if not engaged_users:
        if behind:
            why = f"the only watcher(s) are past it (on S{frontier:02d})"
        elif beyond:
            why = (
                f"it is more than {ahead} season(s) ahead of every watcher "
                "(Jellyseerr re-requests it when they get there)"
            )
        else:
            why = f"no one is actively watching any season of this show (since {_fmt(cutoff)})"
        if sampled_users:
            return finding(
                Category.NEVER_PLAYED,
                ["sampled_only"],
                f"Only sampled: {len(sampled_users)} user(s) played fewer than {threshold} "
                f"episodes, and {why}. {tail}",
            )
        return finding(
            Category.NEVER_PLAYED,
            ["never_played"],
            f"No recorded playback by any of {checked} checked users, and {why}. {tail}",
        )
    if behind:
        return finding(
            Category.REVIEW_CLEANUP,
            ["behind_watchers"],
            f"Everyone watching this show is past this season (on S{frontier:02d}). "
            f"Last played {_fmt(last_at)} by {last_by}; {len(engaged_users)} user(s) watched it. "
            f"{tail}",
        )
    if beyond:
        return finding(
            Category.REVIEW_CLEANUP,
            ["beyond_watchers"],
            f"More than {ahead} season(s) ahead of every watcher; Jellyseerr re-requests it "
            f"when they get there. Last played {_fmt(last_at)} by {last_by}; "
            f"{len(engaged_users)} user(s) watched it. {tail}",
        )
    return finding(
        Category.REVIEW_CLEANUP,
        ["show_inactive"],
        f"No one is actively watching any season of this show since {_fmt(cutoff)}. "
        f"Last played {_fmt(last_at)} by {last_by}; {len(engaged_users)} user(s) watched it. "
        f"{tail}",
    )


def evaluate_seasons(
    facts: list[SeasonFacts], ctx: EvidenceContext, policy: Policy
) -> list[SeasonFinding]:
    return [evaluate_season(f, ctx, policy) for f in facts]
