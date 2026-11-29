"""The cleanup rules"""

from datetime import datetime, timedelta
from enum import StrEnum

from dateutil.relativedelta import relativedelta
from pydantic import BaseModel, Field

from jft.config import Policy
from jft.facts import EvidenceContext, MovieFacts, is_named

GIB = 1024**3


class Category(StrEnum):
    INSUFFICIENT_DATA = "insufficient_data"
    PROTECTED = "protected"
    NEVER_PLAYED = "never_played"
    REVIEW_CLEANUP = "review_cleanup"


class Finding(BaseModel):
    jellyfin_item_id: str
    title: str
    year: int | None
    category: Category
    reasons: list[str]  # machine-readable, first one decided the category
    flags: list[str] = Field(default_factory=list)  # informational, never change the category
    explanation: str
    window_months: int
    cutoff: datetime
    is_uhd: bool
    date_added: datetime | None
    date_added_source: str
    latest_activity: datetime | None
    latest_activity_user: str | None
    users_checked: int
    size_bytes: int
    popularity: float | None = None  # TMDB popularity via Radarr, highest across rows
    tmdb_votes: int | None = None
    radarr_tags: list[str] = Field(default_factory=list)  # union across the movie's rows


def popularity_signals(facts: MovieFacts) -> tuple[float | None, int | None]:
    pops = [r.popularity for r in facts.radarr if r.popularity is not None]
    votes = [r.tmdb_votes for r in facts.radarr if r.tmdb_votes is not None]
    return (max(pops) if pops else None, max(votes) if votes else None)


def radarr_tags(facts: MovieFacts) -> list[str]:
    return sorted({t for r in facts.radarr for t in r.tags})


def date_added(facts: MovieFacts) -> tuple[datetime | None, str]:
    """Radarr's earliest file import date if any"""
    imports = [r.file_added_at for r in facts.radarr if r.has_file and r.file_added_at]
    if imports:
        return min(imports), "radarr"
    return facts.first_seen_at, "first_seen"


def is_uhd(facts: MovieFacts, policy: Policy) -> bool:
    heights = [s.height for s in facts.sources if s.height] + [
        r.resolution for r in facts.radarr if r.resolution
    ]
    return any(h >= policy.uhd_min_height for h in heights)


def total_size(facts: MovieFacts) -> int:
    return sum(s.size_bytes or 0 for s in facts.sources)


def latest_activity(facts: MovieFacts) -> tuple[datetime | None, str | None]:
    best: tuple[datetime, str] | None = None
    for st in facts.states:
        if st.last_played_at and (best is None or st.last_played_at > best[0]):
            best = (st.last_played_at, st.user_name)
    return (best[0], best[1]) if best else (None, None)


def _active_exclusions(facts: MovieFacts, now: datetime):
    return [ex for ex in facts.exclusions if ex.expires_at is None or ex.expires_at > now]


def _fmt(d: datetime | None) -> str:
    return d.date().isoformat() if d else "unknown"


def evaluate(facts: MovieFacts, ctx: EvidenceContext, policy: Policy) -> Finding:
    now = ctx.eval_time
    uhd = is_uhd(facts, policy)
    window = policy.uhd_inactivity_months if uhd else policy.inactivity_months
    cutoff = now - relativedelta(months=window)
    added, added_source = date_added(facts)
    last_at, last_by = latest_activity(facts)
    size = total_size(facts)
    checked = len(facts.users_checked)
    popularity, votes = popularity_signals(facts)
    tags = radarr_tags(facts)

    flags: list[str] = []
    if uhd:
        flags.append("uhd")
    if len(facts.sources) > 1 or len(facts.radarr) > 1:
        flags.append("multi_version")
    if not facts.radarr:
        flags.append("unmanaged")  # no Radarr row: added outside Radarr
    if any(r.matched_by == "filename" for r in facts.radarr):
        flags.append("id_mismatch")  # Jellyfin and Radarr identified the file differently
    if ctx.excluded_users:
        flags.append("users_excluded")
    if facts.date_created and added and facts.date_created < added - timedelta(days=30):
        flags.append("date_created_earlier")

    def finding(category: Category, reasons: list[str], explanation: str) -> Finding:
        return Finding(
            jellyfin_item_id=facts.jellyfin_item_id,
            title=facts.title,
            year=facts.year,
            category=category,
            reasons=reasons,
            flags=flags,
            explanation=explanation,
            window_months=window,
            cutoff=cutoff,
            is_uhd=uhd,
            date_added=added,
            date_added_source=added_source,
            latest_activity=last_at,
            latest_activity_user=last_by,
            users_checked=checked,
            size_bytes=size,
            popularity=popularity,
            tmdb_votes=votes,
            radarr_tags=tags,
        )

    # 1. Doubt. Any of these and nothing below may be trusted.
    doubts: list[str] = []
    if ctx.scan_id is None or ctx.scan_fetched_at is None:
        doubts.append("no_scan")
    elif now - ctx.scan_fetched_at > timedelta(hours=policy.max_evidence_age_hours):
        doubts.append("scan_stale")
    if facts.missing_since is not None:
        doubts.append("missing_from_server")
    if facts.users_failed:
        doubts.append("coverage_failed")
    if checked == 0 and "no_scan" not in doubts:
        doubts.append("no_users_checked")
    if any((st.played or st.play_count > 0) and st.last_played_at is None for st in facts.states):
        doubts.append("playback_without_date")
    if doubts:
        return finding(
            Category.INSUFFICIENT_DATA,
            doubts,
            f"Not enough evidence ({', '.join(doubts)}); {checked} users checked"
            + (f", {len(facts.users_failed)} failed" if facts.users_failed else "")
            + ".",
        )

    # 2. anything that overrides what this app would say
    active = _active_exclusions(facts, now)
    if active:
        ex = active[0]
        kind = "keep rule" if ex.kind == "keep" else f"snoozed until {_fmt(ex.expires_at)}"
        why = f" ({ex.reason})" if ex.reason else ""
        return finding(Category.PROTECTED, [ex.kind], f"Protected by {kind}{why}.")
    if policy.radarr_keep_tag in tags:
        return finding(
            Category.PROTECTED,
            ["radarr_keep_tag"],
            f"Protected by the {policy.radarr_keep_tag!r} tag in Radarr.",
        )

    # 2b. On the watchlist of a user the policy names (decision 0019).
    if facts.watchlisted_by:
        return finding(
            Category.PROTECTED,
            ["watchlist"],
            f"Protected: on the watchlist of {len(facts.watchlisted_by)} user(s) the policy names.",
        )

    # 2c. Watch history of the users the policy names (decision 0020): what they watched
    # completely is kept; what they started is kept for those on the partial list.
    finished = [
        st
        for st in facts.states
        if st.played and is_named(policy.protect_watched_users, st.user_id, st.user_name)
    ]
    if finished:
        return finding(
            Category.PROTECTED,
            ["watched_keep"],
            f"Protected: watched completely by {len(finished)} user(s) whose history the "
            "policy keeps.",
        )
    started = [
        st
        for st in facts.states
        if st.resume_ticks > 0
        and not st.played
        and is_named(policy.protect_partially_watched_users, st.user_id, st.user_name)
    ]
    if started:
        return finding(
            Category.PROTECTED,
            ["partial_keep"],
            f"Protected: partly watched by {len(started)} user(s) whose unfinished titles the "
            "policy keeps.",
        )

    # 3. Favorite.
    if policy.protect_favorites:
        fans = [st.user_name for st in facts.states if st.is_favorite]
        if fans:
            return finding(
                Category.PROTECTED, ["favorite"], f"Protected: favorited by {len(fans)} user(s)."
            )

    # 4. In progress: a resume position whose last play is inside the window
    if policy.protect_in_progress:
        watching = [
            st.user_name
            for st in facts.states
            if st.resume_ticks > 0 and (st.last_played_at is None or st.last_played_at >= cutoff)
        ]
        if watching:
            return finding(
                Category.PROTECTED,
                ["in_progress"],
                f"Protected: {len(watching)} user(s) have a resume position.",
            )
        if any(st.resume_ticks > 0 for st in facts.states):
            flags.append("stale_resume")

    # 4b. Popular online: likely to be watched later, so keep it (off with protect_popular)
    by_votes = (
        policy.protect_popular
        and policy.popular_min_votes is not None
        and votes is not None
        and votes >= policy.popular_min_votes
    )
    by_popularity = (
        policy.protect_popular
        and policy.popular_min_popularity is not None
        and popularity is not None
        and popularity >= policy.popular_min_popularity
    )
    if by_votes or by_popularity:
        parts = []
        if votes is not None:
            parts.append(f"TMDB {votes:,} votes")
        if popularity is not None:
            parts.append(f"popularity {popularity:.0f}")
        return finding(Category.PROTECTED, ["popular"], f"Protected: popular ({', '.join(parts)}).")

    # 5. grace period for additions
    grace = now - relativedelta(months=policy.unwatched_grace_months)
    if added is not None and added >= grace:
        return finding(
            Category.PROTECTED,
            ["recently_added"],
            f"Protected: added {_fmt(added)} ({added_source}), inside the "
            f"{policy.unwatched_grace_months}-month grace period.",
        )

    # 6. Recent activity.
    if last_at is not None and last_at >= cutoff:
        return finding(
            Category.PROTECTED,
            ["recent_activity"],
            f"Protected: last played {_fmt(last_at)} by {last_by}, "
            f"inside the {window}-month window.",
        )

    # 7. Never played at all.
    any_play = any(st.played or st.play_count > 0 or st.last_played_at for st in facts.states)
    gib = size / GIB
    if not any_play:
        return finding(
            Category.NEVER_PLAYED,
            ["never_played"],
            f"No recorded playback by any of {checked} checked users. "
            f"Added {_fmt(added)} ({added_source}). {gib:.1f} GiB.",
        )

    # 8. Everything else (last play is older than the cutoff.)
    return finding(
        Category.REVIEW_CLEANUP,
        ["inactive"],
        f"No recorded playback since {_fmt(cutoff)} among {checked} checked users. "
        f"Last played {_fmt(last_at)} by {last_by}. Added {_fmt(added)} ({added_source}). "
        f"{gib:.1f} GiB.",
    )


def evaluate_all(facts: list[MovieFacts], ctx: EvidenceContext, policy: Policy) -> list[Finding]:
    return [evaluate(f, ctx, policy) for f in facts]
