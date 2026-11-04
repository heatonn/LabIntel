"""Reconcile season monitoring and the series `deletion` tag in Sonarr with the findings.

The mirror of `jft.radarr.tags` for TV (decisions 0009 and 0014). The toolkit's mark for a
season is Sonarr's own per-season flag: a season marked for deletion is **unmonitored**, and
its series carries the owner's `deletion` tag so marked series are filterable. Every
`jft mark --kind seasons` run computes the seasons that *should* be unmonitored for deletion
and the seasons that *are* (as Sonarr reports them right now), then:

- unmonitors candidates that are still monitored;
- re-monitors unmonitored seasons the rules no longer make candidates (the toolkit's own
  marks and the owner's hand-marks alike: "re-monitor if watched again");
- adds the `deletion` tag to a series with at least one marked season, removes it from a
  series with none.

Never touched: specials, seasons without files, series the owner unmonitored as a whole,
and any series tagged `transcoded*` or `needtranscode`, whose unmonitored seasons mean
"transcoded", a state the toolkit must not confuse with "marked for deletion". Seasons that
were already unmonitored before the toolkit first ran are journalled as `preexisting`.
Nothing here deletes a file.
"""

import copy
from dataclasses import dataclass, field
from datetime import UTC, datetime

from jft import __version__
from jft.config import Policy
from jft.db.schema import SonarrSeasonAction
from jft.db.store import SeasonJournalState, Store
from jft.rules import Category
from jft.season_rules import SeasonFinding
from jft.sonarr.client import SonarrClient, SonarrError

TAGGABLE = {Category.REVIEW_CLEANUP, Category.NEVER_PLAYED}


@dataclass(frozen=True)
class SeasonRef:
    sonarr_id: int
    title: str
    season_number: int
    series_jellyfin_id: str | None

    @property
    def label(self) -> str:
        return f"{self.title} S{self.season_number:02d}"


@dataclass
class SeasonPlan:
    tag: str
    unmonitor: list[SeasonRef] = field(default_factory=list)
    monitor: list[SeasonRef] = field(default_factory=list)  # re-monitor
    tag_adds: list[tuple[int, str]] = field(default_factory=list)  # (sonarr id, title)
    tag_removes: list[tuple[int, str]] = field(default_factory=list)
    preexisting: list[SeasonRef] = field(default_factory=list)  # to journal, no write
    skipped_transcoded: list[str] = field(default_factory=list)  # series titles
    skipped_series_unmonitored: list[str] = field(default_factory=list)
    unmanaged: int = 0  # candidate seasons with no Sonarr series
    stale: int = 0  # findings whose Sonarr series is not reported right now

    @property
    def empty(self) -> bool:
        return not (self.unmonitor or self.monitor or self.tag_adds or self.tag_removes)

    @property
    def changes(self) -> int:
        return len(self.unmonitor) + len(self.monitor) + len(self.tag_adds) + len(self.tag_removes)


def _labels(series: dict, tag_names: dict[int, str]) -> set[str]:
    return {tag_names[t] for t in series.get("tags", []) if t in tag_names}


def _file_seasons(series: dict) -> list[dict]:
    return [
        s
        for s in series.get("seasons", [])
        if s.get("seasonNumber", 0) > 0 and s.get("statistics", {}).get("episodeFileCount", 0) > 0
    ]


def plan_seasons(
    *,
    findings: list[SeasonFinding],
    fresh: list[dict],
    tag_names: dict[int, str],
    policy: Policy,
    journal: SeasonJournalState,
    only_series: set[int] | None = None,
    remonitor: bool = True,
) -> SeasonPlan:
    tag = policy.sonarr_deletion_tag
    frozen_labels = set(policy.sonarr_transcoded_tags) | {policy.sonarr_need_transcode_tag}
    by_key = {(f.sonarr_id, f.season_number): f for f in findings if f.sonarr_id is not None}
    present = {s["id"] for s in fresh}
    plan = SeasonPlan(tag=tag)
    for f in findings:
        if f.category in TAGGABLE and f.sonarr_id is None:
            plan.unmanaged += 1
        elif f.sonarr_id is not None and f.sonarr_id not in present:
            plan.stale += 1

    for series in fresh:
        sid, title = series["id"], series.get("title", "?")
        if only_series is not None and sid not in only_series:
            continue
        labels = _labels(series, tag_names)
        if labels & frozen_labels:
            plan.skipped_transcoded.append(title)
            continue
        if not series.get("monitored", True):
            plan.skipped_series_unmonitored.append(title)
            continue
        marked_after: set[int] = set()
        for season in _file_seasons(series):
            num = season["seasonNumber"]
            monitored = bool(season.get("monitored", True))
            f = by_key.get((sid, num))
            ref = SeasonRef(sid, title, num, f.series_jellyfin_id if f else None)
            candidate = f is not None and f.category in TAGGABLE
            if candidate:
                marked_after.add(num)
                if monitored:
                    plan.unmonitor.append(ref)
            elif not monitored:
                undecided = f is None or f.category is Category.INSUFFICIENT_DATA
                if undecided or not remonitor:
                    marked_after.add(num)  # stays as it is
                else:
                    plan.monitor.append(ref)
            if not monitored and (sid, num) not in journal.known:
                plan.preexisting.append(ref)
        has_tag = tag in labels
        if marked_after and not has_tag:
            plan.tag_adds.append((sid, title))
        elif not marked_after and has_tag and sid in journal.tagged_by_toolkit:
            # Only a tag the toolkit added comes off; a series-level tag the owner set by
            # hand (Marvel's Iron Fist, with every season monitored) is theirs to remove.
            plan.tag_removes.append((sid, title))
    for lst in (plan.unmonitor, plan.monitor, plan.preexisting):
        lst.sort(key=lambda r: (r.title, r.season_number))
    plan.tag_adds.sort(key=lambda x: x[1])
    plan.tag_removes.sort(key=lambda x: x[1])
    return plan


def plan_unmark_seasons(
    *,
    fresh: list[dict],
    tag_names: dict[int, str],
    policy: Policy,
    journal: SeasonJournalState,
    only_series: set[int] | None = None,
) -> SeasonPlan:
    """Undo the toolkit's own marks: re-monitor every season it unmonitored, and remove the
    `deletion` tag it added where no owner-marked season remains. Pre-existing marks stay."""
    tag = policy.sonarr_deletion_tag
    plan = SeasonPlan(tag=tag)
    for series in fresh:
        sid, title = series["id"], series.get("title", "?")
        if only_series is not None and sid not in only_series:
            continue
        remaining = 0
        for season in _file_seasons(series):
            num = season["seasonNumber"]
            if season.get("monitored", True):
                continue
            if (sid, num) in journal.unmonitored_by_toolkit:
                plan.monitor.append(SeasonRef(sid, title, num, None))
            else:
                remaining += 1
        if sid in journal.tagged_by_toolkit and tag in _labels(series, tag_names) and not remaining:
            plan.tag_removes.append((sid, title))
    plan.monitor.sort(key=lambda r: (r.title, r.season_number))
    return plan


def describe(plan: SeasonPlan, findings: list[SeasonFinding]) -> list[str]:
    by_key = {(f.sonarr_id, f.season_number): f for f in findings if f.sonarr_id is not None}
    lines: list[str] = []

    def why(ref: SeasonRef) -> str:
        f = by_key.get((ref.sonarr_id, ref.season_number))
        return f"  {f.category.value}: {f.explanation}" if f else "  (no current finding)"

    if plan.unmonitor:
        lines.append(f"Unmonitor {len(plan.unmonitor)} season(s) in Sonarr (marked for deletion):")
        for ref in plan.unmonitor:
            lines.append(f"- {ref.label}")
            lines.append(why(ref))
    if plan.monitor:
        pre = {(r.sonarr_id, r.season_number) for r in plan.preexisting}
        owners = sum(1 for r in plan.monitor if (r.sonarr_id, r.season_number) in pre)
        lines.append(
            f"Re-monitor {len(plan.monitor)} season(s) that no longer qualify"
            + (f" ({owners} of them unmonitored by hand before the toolkit ran)" if owners else "")
            + ":"
        )
        for ref in plan.monitor:
            lines.append(f"+ {ref.label}")
            lines.append(why(ref))
    if plan.tag_adds:
        lines.append(f"Add the '{plan.tag}' tag to {len(plan.tag_adds)} series:")
        lines.extend(f"+ {title}" for _, title in plan.tag_adds)
    if plan.tag_removes:
        lines.append(f"Remove the '{plan.tag}' tag from {len(plan.tag_removes)} series:")
        lines.extend(f"- {title}" for _, title in plan.tag_removes)
    if plan.preexisting:
        lines.append(
            f"{len(plan.preexisting)} season(s) were already unmonitored before the toolkit; "
            "they will be journalled as pre-existing."
        )
    if plan.skipped_transcoded:
        shown = ", ".join(plan.skipped_transcoded[:5])
        more = "..." if len(plan.skipped_transcoded) > 5 else ""
        lines.append(
            f"Left alone: {len(plan.skipped_transcoded)} series tagged transcoded/needtranscode "
            f"({shown}{more})."
        )
    if plan.skipped_series_unmonitored:
        lines.append(
            f"Left alone: {len(plan.skipped_series_unmonitored)} series unmonitored as a whole by "
            "the owner."
        )
    if plan.unmanaged:
        lines.append(
            f"{plan.unmanaged} candidate season(s) have no Sonarr series; nothing to mark."
        )
    if plan.stale:
        lines.append(f"{plan.stale} finding(s) refer to series Sonarr no longer reports; rescan.")
    if plan.empty:
        lines.append("Nothing to do: Sonarr already matches the findings.")
    return lines


@dataclass
class ApplyResult:
    unmonitored: int = 0
    monitored: int = 0
    tags_added: int = 0
    tags_removed: int = 0
    failed: int = 0


def apply_plan(
    plan: SeasonPlan,
    client: SonarrClient,
    store: Store,
    findings: list[SeasonFinding],
    scan_id: int | None,
) -> ApplyResult:
    """One PUT per series, each the series as fetched with only monitoring and tags changed;
    every season and tag change journalled, failures included."""
    by_key = {(f.sonarr_id, f.season_number): f for f in findings if f.sonarr_id is not None}
    now = datetime.now(UTC)
    result = ApplyResult()
    actions: list[SonarrSeasonAction] = []

    def journal(
        sid: int,
        title: str,
        num: int | None,
        action: str,
        tag: str | None,
        ok: bool,
        error: str | None,
    ) -> None:
        f = by_key.get((sid, num)) if num is not None else None
        actions.append(
            SonarrSeasonAction(
                created_at=now,
                scan_id=scan_id,
                sonarr_id=sid,
                series_id=None,  # resolved by the store from the Sonarr match
                title=title,
                season_number=num,
                action=action,
                tag=tag,
                category=f.category.value if f else None,
                explanation=f.explanation if f else None,
                toolkit_version=__version__,
                ok=ok,
                error=error,
            )
        )

    # Group every change by series.
    per_series: dict[int, dict] = {}
    for ref in plan.unmonitor:
        per_series.setdefault(ref.sonarr_id, {"title": ref.title, "off": [], "on": [], "tag": None})
        per_series[ref.sonarr_id]["off"].append(ref.season_number)
    for ref in plan.monitor:
        per_series.setdefault(ref.sonarr_id, {"title": ref.title, "off": [], "on": [], "tag": None})
        per_series[ref.sonarr_id]["on"].append(ref.season_number)
    for sid, title in plan.tag_adds:
        per_series.setdefault(sid, {"title": title, "off": [], "on": [], "tag": None})["tag"] = (
            "add"
        )
    for sid, title in plan.tag_removes:
        per_series.setdefault(sid, {"title": title, "off": [], "on": [], "tag": None})["tag"] = (
            "remove"
        )

    tag_id: int | None = None
    if any(v["tag"] for v in per_series.values()):
        try:
            tag_id = client.ensure_tag(plan.tag)
        except SonarrError as e:
            for sid, v in per_series.items():
                if v["tag"]:
                    journal(sid, v["title"], None, f"tag_{v['tag']}", plan.tag, False, str(e))
                    result.failed += 1
                    v["tag"] = None

    for sid, v in per_series.items():
        body = client.raw_series(sid)
        if body is None:
            err = "series not in the last fetch"
            for num in v["off"]:
                journal(sid, v["title"], num, "unmonitor", None, False, err)
            for num in v["on"]:
                journal(sid, v["title"], num, "monitor", None, False, err)
            result.failed += len(v["off"]) + len(v["on"])
            continue
        body = copy.deepcopy(body)
        for season in body.get("seasons", []):
            if season.get("seasonNumber") in v["off"]:
                season["monitored"] = False
            elif season.get("seasonNumber") in v["on"]:
                season["monitored"] = True
        if v["tag"] == "add" and tag_id is not None:
            body["tags"] = sorted(set(body.get("tags", [])) | {tag_id})
        elif v["tag"] == "remove" and tag_id is not None:
            body["tags"] = sorted(set(body.get("tags", [])) - {tag_id})
        try:
            client.update_series(body)
            error = None
        except SonarrError as e:
            error = str(e)
        ok = error is None
        for num in v["off"]:
            journal(sid, v["title"], num, "unmonitor", None, ok, error)
            if ok:
                store.set_sonarr_season_monitored(sid, num, False)
        for num in v["on"]:
            journal(sid, v["title"], num, "monitor", None, ok, error)
            if ok:
                store.set_sonarr_season_monitored(sid, num, True)
        if v["tag"] and tag_id is not None:
            journal(sid, v["title"], None, f"tag_{v['tag']}", plan.tag, ok, error)
        if ok:
            result.unmonitored += len(v["off"])
            result.monitored += len(v["on"])
            if v["tag"] == "add":
                result.tags_added += 1
            elif v["tag"] == "remove":
                result.tags_removed += 1
            if v["tag"]:
                names = client.tags()
                store.set_sonarr_series_tags(
                    sid, sorted(names[t] for t in body.get("tags", []) if t in names)
                )
        else:
            result.failed += len(v["off"]) + len(v["on"]) + (1 if v["tag"] else 0)

    for ref in plan.preexisting:
        journal(ref.sonarr_id, ref.title, ref.season_number, "preexisting", None, True, None)
    store.add_season_actions(actions)
    return result
