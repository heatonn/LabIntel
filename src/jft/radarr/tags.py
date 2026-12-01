"""Reconcile Radarr tags with the current findings (decisions 0005 and 0006).

The `deletion` tag is a view of the rules: every `jft mark` run computes the rows that
*should* carry it and the rows that *do* (as Radarr reports them right now), then adds and
removes the difference. A tag the owner removed by hand comes back if the movie still
qualifies; the way to keep a movie is a keep rule or the `keep` tag. A row carries at most
one of the toolkit's dispositions (`deletion` or `transcode`); swapping needs `--replace`.
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime

from jft import __version__
from jft.config import Policy
from jft.db.schema import RadarrMovie, RadarrTagAction
from jft.db.store import Store
from jft.radarr.client import RadarrClient, RadarrError
from jft.radarr.fetch import RadarrSnapshot
from jft.rules import Category, Finding

TAGGABLE = {Category.REVIEW_CLEANUP, Category.NEVER_PLAYED}


@dataclass(frozen=True)
class RowRef:
    instance: str
    radarr_id: int
    title: str
    jellyfin_item_id: str | None


@dataclass
class TagPlan:
    tag: str
    adds: list[RowRef] = field(default_factory=list)
    removes: list[RowRef] = field(default_factory=list)
    # rows that would get `tag` but carry the other disposition; blocked unless --replace
    conflicts: list[tuple[RowRef, str]] = field(default_factory=list)
    # the other-disposition tag to strip when --replace is on, per row
    replaces: list[tuple[RowRef, str]] = field(default_factory=list)
    # candidates skipped because a keep tag or keep rule protects them (informational)
    kept: list[RowRef] = field(default_factory=list)
    stale_rows: int = 0  # rows in the database that Radarr no longer reports
    undecided: int = 0  # tagged rows whose movie is insufficient_data now: tag left in place

    @property
    def empty(self) -> bool:
        return not self.adds and not self.removes and not self.replaces


def _current_tags(fresh: RadarrSnapshot) -> dict[tuple[str, int], list[str]]:
    return {(m.instance, m.radarr_id): list(m.tags) for m in fresh.movies}


def plan_tags(
    *,
    tag: str,
    findings: list[Finding],
    rows: list[RadarrMovie],
    fresh: RadarrSnapshot,
    policy: Policy,
    only_instance: str | None = None,
    only_items: set[str] | None = None,
    replace: bool = False,
    desired_override: set[tuple[str, int]] | None = None,
) -> TagPlan:
    """Decide which rows should carry `tag` after this run.

    For the deletion tag the desired set is every Radarr row (with a file) of a movie whose
    finding is review_cleanup or never_played, minus anything the keep tag protects. For
    the transcode tag there is no automatic source yet (that is the Compression Lab), so
    `desired_override` names the rows explicitly.
    """
    by_item = {f.jellyfin_item_id: f for f in findings}
    current = _current_tags(fresh)
    ok_instances = {i.name for i in fresh.instances if i.status == "ok"}
    other = (
        policy.radarr_transcode_tag
        if tag == policy.radarr_deletion_tag
        else policy.radarr_deletion_tag
    )
    plan = TagPlan(tag=tag)

    desired: set[tuple[str, int]] = set()
    refs: dict[tuple[str, int], RowRef] = {}
    for row in rows:
        key = (row.instance, row.radarr_id)
        if key not in current:
            plan.stale_rows += 1
            continue
        if row.instance not in ok_instances:
            continue
        jid = row.movie.jellyfin_item_id if row.movie else None
        ref = RowRef(row.instance, row.radarr_id, row.title, jid)
        refs[key] = ref
        if only_instance and row.instance != only_instance:
            continue
        if desired_override is not None:
            if key in desired_override:
                desired.add(key)
            continue
        finding = by_item.get(jid) if jid else None
        if finding is None or finding.category not in TAGGABLE or not row.has_file:
            continue
        if only_items is not None and jid not in only_items:
            continue
        if policy.radarr_keep_tag in current[key]:
            plan.kept.append(ref)
            continue
        desired.add(key)

    for key, ref in refs.items():
        has_tag = tag in current[key]
        has_other = other in current[key]
        if key in desired:
            if has_other:
                if replace:
                    plan.replaces.append((ref, other))
                    if not has_tag:
                        plan.adds.append(ref)
                else:
                    plan.conflicts.append((ref, other))
            elif not has_tag:
                plan.adds.append(ref)
        elif has_tag:
            if only_instance and ref.instance != only_instance:
                continue
            f = by_item.get(ref.jellyfin_item_id) if ref.jellyfin_item_id else None
            if f is not None and f.category is Category.INSUFFICIENT_DATA:
                plan.undecided += 1  # "could not tell" never removes a mark (decision 0018)
                continue
            plan.removes.append(ref)
    plan.adds.sort(key=lambda r: (r.instance, r.title))
    plan.removes.sort(key=lambda r: (r.instance, r.title))
    return plan


def plan_unmark(
    *,
    tag: str,
    rows: list[RadarrMovie],
    fresh: RadarrSnapshot,
    only_instance: str | None = None,
    only_items: set[str] | None = None,
) -> TagPlan:
    """Remove `tag` from every row that carries it (or only the named movies)."""
    current = _current_tags(fresh)
    ok_instances = {i.name for i in fresh.instances if i.status == "ok"}
    plan = TagPlan(tag=tag)
    for row in rows:
        key = (row.instance, row.radarr_id)
        if key not in current or row.instance not in ok_instances:
            continue
        if only_instance and row.instance != only_instance:
            continue
        jid = row.movie.jellyfin_item_id if row.movie else None
        if only_items is not None and jid not in only_items:
            continue
        if tag in current[key]:
            plan.removes.append(RowRef(row.instance, row.radarr_id, row.title, jid))
    plan.removes.sort(key=lambda r: (r.instance, r.title))
    return plan


def describe(plan: TagPlan, findings: list[Finding]) -> list[str]:
    by_item = {f.jellyfin_item_id: f for f in findings}
    lines: list[str] = []

    def why(ref: RowRef) -> str:
        f = by_item.get(ref.jellyfin_item_id) if ref.jellyfin_item_id else None
        return f"  {f.category.value}: {f.explanation}" if f else "  (no current finding)"

    if plan.adds:
        lines.append(f"Add '{plan.tag}' to {len(plan.adds)} row(s):")
        for ref in plan.adds:
            lines.append(f"+ [{ref.instance}] {ref.title}")
            lines.append(why(ref))
    if plan.replaces:
        lines.append(f"Replace the other disposition on {len(plan.replaces)} row(s):")
        for ref, old in plan.replaces:
            lines.append(f"~ [{ref.instance}] {ref.title}: '{old}' -> '{plan.tag}'")
    if plan.removes:
        lines.append(f"Remove '{plan.tag}' from {len(plan.removes)} row(s) that no longer qualify:")
        for ref in plan.removes:
            lines.append(f"- [{ref.instance}] {ref.title}")
            lines.append(why(ref))
    if plan.conflicts:
        lines.append(
            f"Blocked: {len(plan.conflicts)} row(s) carry the other disposition; "
            "pass --replace to swap it:"
        )
        for ref, old in plan.conflicts:
            lines.append(f"! [{ref.instance}] {ref.title} has '{old}'")
    if plan.kept:
        lines.append(f"Skipped {len(plan.kept)} candidate(s) protected by the keep tag in Radarr.")
    if plan.undecided:
        lines.append(
            f"{plan.undecided} tagged row(s) are undecided (insufficient data); their tag stays."
        )
    if plan.stale_rows:
        lines.append(f"{plan.stale_rows} stored row(s) are no longer reported by Radarr; rescan.")
    if plan.empty and not plan.conflicts:
        lines.append(f"Nothing to do: '{plan.tag}' already matches the findings.")
    return lines


@dataclass
class ApplyResult:
    added: int = 0
    removed: int = 0
    failed: int = 0


def apply_plan(
    plan: TagPlan,
    clients: dict[str, RadarrClient],
    store: Store,
    findings: list[Finding],
    scan_id: int | None,
) -> ApplyResult:
    """Make the writes, one editor call per instance per action, and journal every row."""
    by_item = {f.jellyfin_item_id: f for f in findings}
    now = datetime.now(UTC)
    result = ApplyResult()
    actions: list[RadarrTagAction] = []

    def journal(ref: RowRef, tag: str, action: str, ok: bool, error: str | None) -> None:
        f = by_item.get(ref.jellyfin_item_id) if ref.jellyfin_item_id else None
        actions.append(
            RadarrTagAction(
                created_at=now,
                scan_id=scan_id,
                instance=ref.instance,
                radarr_id=ref.radarr_id,
                movie_id=None,
                title=ref.title,
                tag=tag,
                action=action,
                category=f.category.value if f else None,
                explanation=f.explanation if f else None,
                toolkit_version=__version__,
                ok=ok,
                error=error,
            )
        )

    # (instance, tag, action) -> rows
    batches: dict[tuple[str, str, str], list[RowRef]] = {}
    for ref, old in plan.replaces:
        batches.setdefault((ref.instance, old, "remove"), []).append(ref)
    for ref in plan.adds:
        batches.setdefault((ref.instance, plan.tag, "add"), []).append(ref)
    for ref in plan.removes:
        batches.setdefault((ref.instance, plan.tag, "remove"), []).append(ref)

    for (instance, tag, action), refs in batches.items():
        client = clients[instance]
        try:
            tag_id = client.ensure_tag(tag)
            client.apply_tag([r.radarr_id for r in refs], tag_id, action)
        except RadarrError as e:
            for ref in refs:
                journal(ref, tag, action, False, str(e))
            result.failed += len(refs)
            continue
        for ref in refs:
            journal(ref, tag, action, True, None)
            if action == "add":
                result.added += 1
            else:
                result.removed += 1

    store.add_tag_actions(actions)
    # Mirror the outcome into the stored tags so the next report reflects it before a rescan.
    fresh_tags = {}
    for a in actions:
        if a.ok:
            fresh_tags.setdefault((a.instance, a.radarr_id), None)
    for instance, client in clients.items():
        if any(k[0] == instance for k in fresh_tags):
            try:
                names = client.tags()
                for m in client.movies():
                    if (instance, m.id) in fresh_tags:
                        store.set_radarr_tags(
                            instance, m.id, [names[t] for t in m.tags if t in names]
                        )
            except RadarrError:
                pass  # the journal has the truth; the next scan refreshes the rest
    return result
