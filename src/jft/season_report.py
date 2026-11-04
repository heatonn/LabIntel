"""Season findings as text, CSV and JSON: the TV counterpart of `jft.report`.

One row per season. Usernames are scrubbed unless asked for, as for movies. Sizes are
Sonarr's bytes on disk for the season's files, selected for review; reclaim is unknown.
"""

import csv
import io
import json
import re
from collections import Counter
from collections.abc import Iterable

from jft.config import Policy
from jft.facts import EvidenceContext
from jft.report import SortKey, _iso
from jft.rules import GIB, Category
from jft.season_rules import SeasonFinding, Tier

COLUMNS = [
    "kind",
    "series_jellyfin_id",
    "series_title",
    "year",
    "season_number",
    "season_jellyfin_id",
    "tier",
    "category",
    "reasons",
    "flags",
    "explanation",
    "window_months",
    "cutoff",
    "date_added",
    "date_added_source",
    "latest_activity",
    "latest_activity_user",
    "users_checked",
    "users_engaged",
    "users_sampled",
    "episode_count",
    "file_count",
    "size_bytes",
    "size_gib",
    "votes",
    "sonarr_tags",
    "monitored",
]


def sort_season_findings(
    findings: Iterable[SeasonFinding], by: SortKey = "activity"
) -> list[SeasonFinding]:
    def when(f: SeasonFinding) -> float:
        return f.latest_activity.timestamp() if f.latest_activity else float("-inf")

    def ident(f: SeasonFinding) -> tuple:
        return (f.series_title, f.season_number if f.season_number is not None else -1)

    if by == "size":
        return sorted(findings, key=lambda f: (-f.size_bytes, when(f), ident(f)))
    return sorted(findings, key=lambda f: (when(f), -f.size_bytes, ident(f)))


_PARTWAY = re.compile(r"\(.+?: (\d+ of \d+ episodes)\)")


def scrub_users(f: SeasonFinding) -> SeasonFinding:
    """Drop usernames from the finding and its sentence (both forms the rules write)."""
    text = f.explanation
    if f.latest_activity_user:
        text = text.replace(f"by {f.latest_activity_user}", "by a user")
    text = _PARTWAY.sub(r"(a user: \1)", text)
    return f.model_copy(update={"latest_activity_user": None, "explanation": text})


def row(f: SeasonFinding, include_users: bool) -> dict:
    if not include_users:
        f = scrub_users(f)
    return {
        "kind": "season",
        "series_jellyfin_id": f.series_jellyfin_id,
        "series_title": f.series_title,
        "year": f.year,
        "season_number": f.season_number,
        "season_jellyfin_id": f.season_jellyfin_id,
        "tier": f.tier.value,
        "category": f.category.value,
        "reasons": ";".join(f.reasons),
        "flags": ";".join(f.flags),
        "explanation": f.explanation,
        "window_months": f.window_months,
        "cutoff": _iso(f.cutoff),
        "date_added": _iso(f.date_added),
        "date_added_source": f.date_added_source,
        "latest_activity": _iso(f.latest_activity),
        "latest_activity_user": f.latest_activity_user,
        "users_checked": f.users_checked,
        "users_engaged": f.users_engaged,
        "users_sampled": f.users_sampled,
        "episode_count": f.episode_count,
        "file_count": f.file_count,
        "size_bytes": f.size_bytes,
        "size_gib": round(f.size_bytes / GIB, 2),
        "votes": f.votes,
        "sonarr_tags": ";".join(f.sonarr_tags),
        "monitored": f.monitored,
    }


def to_csv(findings: list[SeasonFinding], include_users: bool = False) -> str:
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=COLUMNS, lineterminator="\n")
    writer.writeheader()
    for f in findings:
        writer.writerow(row(f, include_users))
    return out.getvalue()


def to_json(
    ctx: EvidenceContext,
    policy: Policy,
    findings: list[SeasonFinding],
    include_users: bool = False,
) -> str:
    doc = {
        "kind": "seasons",
        "generated_at": _iso(ctx.eval_time),
        "scan_id": ctx.scan_id,
        "scan_status": ctx.scan_status,
        "scan_fetched_at": _iso(ctx.scan_fetched_at),
        "policy_version": policy.policy_version,
        "inactivity_months": policy.inactivity_months,
        "unwatched_grace_months": policy.unwatched_grace_months,
        "first_season_inactivity_months": policy.first_season_inactivity_months,
        "last_season_recent_air_months": policy.last_season_recent_air_months,
        "season_min_episodes_played": policy.season_min_episodes_played,
        "users_in_scope": len(ctx.in_scope_users),
        "users_excluded_by_policy": len(ctx.excluded_users),
        "size_note": "size_bytes is Sonarr's bytes on disk selected for review; reclaim: unknown",
        "findings": [row(f, include_users) for f in findings],
    }
    return json.dumps(doc, indent=2)


def summary_lines(ctx: EvidenceContext, policy: Policy, findings: list[SeasonFinding]) -> list[str]:
    now = ctx.eval_time
    age_h = (now - ctx.scan_fetched_at).total_seconds() / 3600 if ctx.scan_fetched_at else 0
    lines = [
        f"Scan:      #{ctx.scan_id} ({ctx.scan_status}), {age_h:.1f} h old (shows)",
        f"Users:     {len(ctx.in_scope_users)} in scope, {len(ctx.excluded_users)} excluded "
        f"by policy, {len(ctx.missing_users)} gone from server",
        f"Policy:    v{policy.policy_version}, {policy.inactivity_months}-month window "
        f"({policy.first_season_inactivity_months} for first seasons), "
        f"{policy.season_min_episodes_played} episodes to count as watched",
        "",
        f"{'Category':<20}{'Seasons':>8}{'GiB':>10}",
    ]
    for cat in Category:
        rows = [f for f in findings if f.category is cat]
        lines.append(f"{cat.value:<20}{len(rows):>8}{sum(f.size_bytes for f in rows) / GIB:>10.1f}")
    lines.append("")
    tiers = Counter(f.tier for f in findings)
    lines.append("Tiers: " + ", ".join(f"{t.value} {tiers[t]}" for t in Tier if tiers[t]))
    lines.append("Sizes are Sonarr's bytes on disk selected for review. Reclaim: unknown.")
    reasons = Counter(
        f.reasons[0]
        for f in findings
        if f.category in (Category.PROTECTED, Category.INSUFFICIENT_DATA)
    )
    if reasons:
        lines.append(
            "Why protected / doubted: " + ", ".join(f"{k} {v}" for k, v in reasons.most_common())
        )
    flags = Counter(flag for f in findings for flag in f.flags)
    if flags:
        lines.append("Flags: " + ", ".join(f"{k} {v}" for k, v in flags.most_common()))
    large = [f for f in findings if "large" in f.flags and f.category is Category.PROTECTED]
    if large:
        lines.append("")
        lines.append(
            f"Transcode candidates ({len(large)}): protected seasons over "
            f"{policy.large_season_gib:g} GiB."
        )
        for f in sorted(large, key=lambda f: -f.size_bytes)[:10]:
            lines.append(f"- {f.label}  {f.size_bytes / GIB:.0f} GiB  ({f.reasons[0]})")
    return lines


def listing_lines(findings: list[SeasonFinding], include_users: bool, limit: int) -> list[str]:
    lines = []
    for f in findings[:limit]:
        shown = f if include_users else scrub_users(f)
        year = f" ({shown.year})" if shown.year else ""
        extras = [shown.tier.value, *shown.flags]
        if shown.votes is not None:
            extras.append(f"{shown.votes:,} votes")
        lines.append(f"- {shown.label}{year}  [{', '.join(extras)}]")
        lines.append(f"    {shown.explanation}")
    return lines
