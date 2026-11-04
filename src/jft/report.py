"""Turn findings into something a person reads or another tool imports.

Text summary, CSV and JSON. Usernames are left out unless asked for: watch history is
personal data (blueprint §10). Sizes are logical bytes selected for review, never a promise
of reclaimable space.
"""

import csv
import io
import json
from collections import Counter
from collections.abc import Iterable
from datetime import datetime
from typing import Literal

from jft.config import Policy
from jft.facts import EvidenceContext
from jft.rules import GIB, Category, Finding

SortKey = Literal["activity", "size"]

COLUMNS = [
    "jellyfin_item_id",
    "title",
    "year",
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
    "size_bytes",
    "size_gib",
    "is_uhd",
    "popularity",
    "tmdb_votes",
    "radarr_tags",
]


def sort_findings(findings: Iterable[Finding], by: SortKey = "activity") -> list[Finding]:
    """Default: oldest activity first (never played before anything dated), then largest,
    then a stable ID. `size`: largest first, then oldest activity."""

    def when(f: Finding) -> float:
        return f.latest_activity.timestamp() if f.latest_activity else float("-inf")

    if by == "size":
        return sorted(findings, key=lambda f: (-f.size_bytes, when(f), f.jellyfin_item_id))
    return sorted(findings, key=lambda f: (when(f), -f.size_bytes, f.jellyfin_item_id))


def scrub_users(f: Finding) -> Finding:
    """Drop the username from the finding and its sentence."""
    text = f.explanation
    if f.latest_activity_user:
        text = text.replace(f"by {f.latest_activity_user}", "by a user")
    return f.model_copy(update={"latest_activity_user": None, "explanation": text})


def _iso(d: datetime | None) -> str | None:
    return d.isoformat() if d else None


def row(f: Finding, include_users: bool) -> dict:
    if not include_users:
        f = scrub_users(f)
    return {
        "jellyfin_item_id": f.jellyfin_item_id,
        "title": f.title,
        "year": f.year,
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
        "size_bytes": f.size_bytes,
        "size_gib": round(f.size_bytes / GIB, 2),
        "is_uhd": f.is_uhd,
        "popularity": f.popularity,
        "tmdb_votes": f.tmdb_votes,
        "radarr_tags": ";".join(f.radarr_tags),
    }


def to_csv(findings: list[Finding], include_users: bool = False) -> str:
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=COLUMNS, lineterminator="\n")
    writer.writeheader()
    for f in findings:
        writer.writerow(row(f, include_users))
    return out.getvalue()


def to_json(
    ctx: EvidenceContext, policy: Policy, findings: list[Finding], include_users: bool = False
) -> str:
    doc = {
        "generated_at": _iso(ctx.eval_time),
        "scan_id": ctx.scan_id,
        "scan_status": ctx.scan_status,
        "scan_fetched_at": _iso(ctx.scan_fetched_at),
        "policy_version": policy.policy_version,
        "inactivity_months": policy.inactivity_months,
        "uhd_inactivity_months": policy.uhd_inactivity_months,
        "unwatched_grace_months": policy.unwatched_grace_months,
        "users_in_scope": len(ctx.in_scope_users),
        "users_excluded_by_policy": len(ctx.excluded_users),
        "size_note": (
            "size_bytes is logical bytes selected for review; immediate pool reclaim: unknown"
        ),
        "findings": [row(f, include_users) for f in findings],
    }
    return json.dumps(doc, indent=2)


def summary_lines(ctx: EvidenceContext, policy: Policy, findings: list[Finding]) -> list[str]:
    now = ctx.eval_time
    age_h = (now - ctx.scan_fetched_at).total_seconds() / 3600 if ctx.scan_fetched_at else 0
    lines = [
        f"Scan:      #{ctx.scan_id} ({ctx.scan_status}), {age_h:.1f} h old",
        f"Users:     {len(ctx.in_scope_users)} in scope, {len(ctx.excluded_users)} excluded "
        f"by policy, {len(ctx.missing_users)} gone from server",
        f"Policy:    v{policy.policy_version}, {policy.inactivity_months}-month window "
        f"({policy.uhd_inactivity_months} for 4K)",
        "",
        f"{'Category':<20}{'Movies':>8}{'GiB':>10}",
    ]
    for cat in Category:
        rows = [f for f in findings if f.category is cat]
        lines.append(f"{cat.value:<20}{len(rows):>8}{sum(f.size_bytes for f in rows) / GIB:>10.1f}")
    lines.append("")
    lines.append("Sizes are logical bytes selected for review. Immediate pool reclaim: unknown.")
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
    mismatched = [f for f in findings if "id_mismatch" in f.flags]
    if mismatched:
        lines.append("")
        lines.append(
            f"Fix in Jellyfin ({len(mismatched)}): Radarr and Jellyfin identified these files "
            "as different films; use Identify in Jellyfin."
        )
        for f in sorted(mismatched, key=lambda f: f.title):
            lines.append(f"- {f.title}" + (f" ({f.year})" if f.year else ""))
    return lines


def listing_lines(findings: list[Finding], include_users: bool, limit: int) -> list[str]:
    lines = []
    for f in findings[:limit]:
        shown = f if include_users else scrub_users(f)
        year = f" ({shown.year})" if shown.year else ""
        extras = list(shown.flags)
        if shown.tmdb_votes is not None:
            extras.append(f"tmdb {shown.tmdb_votes:,} votes")
        if shown.is_uhd and "multi_version" in shown.flags:
            extras.append("4K copy is the reviewable part")
        tail = f"  [{', '.join(extras)}]" if extras else ""
        lines.append(f"- {shown.title}{year}{tail}")
        lines.append(f"    {shown.explanation}")
    return lines
