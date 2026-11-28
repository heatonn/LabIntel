"""Keep a Jellyfin collection in step with the current candidates (decision 0017).

The owner asked for a "Leaving Soon" collection so the server's users can see what is on
its way out. The collection mirrors the findings: every movie and every season whose
category is never_played or review_cleanup is in it, nothing else is. Each `jft collection`
run computes the items that should be in it and the items that are, then adds and removes
the difference, after one confirmation. Collection membership is metadata in Jellyfin;
nothing here touches a file, a library item or anyone's watch state.
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime

from jft import __version__
from jft.config import Policy
from jft.db.schema import JellyfinCollectionAction
from jft.db.store import Store
from jft.jellyfin.client import JellyfinClient, JellyfinError
from jft.rules import Category, Finding
from jft.season_rules import SeasonFinding

CANDIDATE = {Category.NEVER_PLAYED, Category.REVIEW_CLEANUP}


def warning_policy(policy: Policy) -> Policy:
    """The policy the collection is judged with: every window shortened by
    `leaving_soon_warning_months`, so the collection shows what the marks will find that
    many months from now. Windows never drop below one month."""
    w = policy.leaving_soon_warning_months
    return policy.model_copy(
        update={
            "inactivity_months": max(1, policy.inactivity_months - w),
            "uhd_inactivity_months": max(1, policy.uhd_inactivity_months - w),
            "unwatched_grace_months": max(1, policy.unwatched_grace_months - w),
        }
    )


@dataclass(frozen=True)
class ItemRef:
    item_id: str
    title: str
    kind: str  # movie / season


@dataclass
class CollectionPlan:
    name: str
    collection_id: str | None  # None: the collection does not exist yet
    adds: list[ItemRef] = field(default_factory=list)
    removes: list[ItemRef] = field(default_factory=list)
    unchanged: int = 0
    held: int = 0  # in the collection, undecided by the rules right now: left in place

    @property
    def empty(self) -> bool:
        return not self.adds and not self.removes and self.collection_id is not None

    @property
    def changes(self) -> int:
        return len(self.adds) + len(self.removes) + (0 if self.collection_id else 1)


def desired_items(
    movies: list[Finding], seasons: list[SeasonFinding], policy: Policy
) -> dict[str, ItemRef]:
    """Jellyfin item id -> ref for every current candidate that Jellyfin knows.

    Seasons on a series tagged transcoded or needtranscode are left out, as `jft mark`
    leaves those series alone (0014): they are not leaving, whatever the rules say. A show
    whose every judged season is leaving is one entry, the series; a partly leaving show
    contributes its leaving seasons.
    """
    frozen = set(policy.sonarr_transcoded_tags) | {policy.sonarr_need_transcode_tag}
    wanted: dict[str, ItemRef] = {}
    for f in movies:
        if f.category in CANDIDATE:
            title = f"{f.title} ({f.year})" if f.year else f.title
            wanted[f.jellyfin_item_id] = ItemRef(f.jellyfin_item_id, title, "movie")

    # Shows: when every judged season of a series is leaving, the series itself goes in
    # (the owner, 25 Nov 2026: a show that is wholly leaving should show as the show);
    # otherwise the leaving seasons go in one by one.
    by_series: dict[str, list[SeasonFinding]] = {}
    for f in seasons:
        if f.series_jellyfin_id and not (frozen & set(f.sonarr_tags)):
            by_series.setdefault(f.series_jellyfin_id, []).append(f)
    for series_id, findings in by_series.items():
        judged = [f for f in findings if f.category is not Category.INSUFFICIENT_DATA]
        leaving = [f for f in judged if f.category in CANDIDATE]
        if not leaving:
            continue
        if len(leaving) == len(judged):
            title = findings[0].series_title
            title = f"{title} ({findings[0].year})" if findings[0].year else title
            wanted[series_id] = ItemRef(series_id, title, "series")
            continue
        for f in leaving:
            if f.season_jellyfin_id:
                wanted[f.season_jellyfin_id] = ItemRef(f.season_jellyfin_id, f.label, "season")
    return wanted


def undecided_items(movies: list[Finding], seasons: list[SeasonFinding]) -> set[str]:
    """Jellyfin ids the rules could not judge: movies and seasons with insufficient data,
    and series with no judged season at all. An undecided item already in the collection
    stays there; "we could not tell" is never a reason to take it out (decision 0018)."""
    doubted = {f.jellyfin_item_id for f in movies if f.category is Category.INSUFFICIENT_DATA}
    judged_series: set[str] = set()
    seen_series: set[str] = set()
    for f in seasons:
        if f.category is Category.INSUFFICIENT_DATA:
            if f.season_jellyfin_id:
                doubted.add(f.season_jellyfin_id)
        elif f.series_jellyfin_id:
            judged_series.add(f.series_jellyfin_id)
        if f.series_jellyfin_id:
            seen_series.add(f.series_jellyfin_id)
    return doubted | (seen_series - judged_series)


def plan_collection(
    *,
    name: str,
    collection_id: str | None,
    current: dict[str, str],  # item id -> name, as the collection holds them now
    desired: dict[str, ItemRef],
    undecided: set[str] | frozenset[str] = frozenset(),
) -> CollectionPlan:
    plan = CollectionPlan(name=name, collection_id=collection_id)
    for item_id, ref in desired.items():
        if item_id in current:
            plan.unchanged += 1
        else:
            plan.adds.append(ref)
    for item_id, title in current.items():
        if item_id in desired:
            continue
        if item_id in undecided:
            plan.held += 1
        else:
            plan.removes.append(ItemRef(item_id, title, "item"))
    plan.adds.sort(key=lambda r: (r.kind, r.title))
    plan.removes.sort(key=lambda r: r.title)
    return plan


def describe(plan: CollectionPlan) -> list[str]:
    lines: list[str] = []
    if plan.collection_id is None:
        lines.append(f"Create the collection '{plan.name}' in Jellyfin.")
    if plan.adds:
        lines.append(f"Add {len(plan.adds)} item(s) to '{plan.name}':")
        lines.extend(f"+ [{r.kind}] {r.title}" for r in plan.adds)
    if plan.removes:
        lines.append(f"Remove {len(plan.removes)} item(s) that are no longer candidates:")
        lines.extend(f"- {r.title}" for r in plan.removes)
    if plan.unchanged:
        lines.append(f"{plan.unchanged} item(s) already in the collection stay.")
    if plan.held:
        lines.append(
            f"{plan.held} item(s) in the collection are undecided (insufficient data) and stay "
            "as they are."
        )
    if plan.empty:
        lines.append(f"Nothing to do: '{plan.name}' already matches the findings.")
    return lines


@dataclass
class ApplyResult:
    created: bool = False
    added: int = 0
    removed: int = 0
    failed: int = 0


def apply_plan(
    plan: CollectionPlan, client: JellyfinClient, store: Store, scan_id: int | None
) -> ApplyResult:
    now = datetime.now(UTC)
    result = ApplyResult()
    actions: list[JellyfinCollectionAction] = []
    collection_id = plan.collection_id

    def journal(ref: ItemRef | None, action: str, ok: bool, error: str | None) -> None:
        actions.append(
            JellyfinCollectionAction(
                created_at=now,
                scan_id=scan_id,
                collection_id=collection_id or "",
                collection_name=plan.name,
                item_id=ref.item_id if ref else None,
                title=ref.title if ref else plan.name,
                kind=ref.kind if ref else "collection",
                action=action,
                toolkit_version=__version__,
                ok=ok,
                error=error,
            )
        )

    adds = list(plan.adds)
    if collection_id is None:
        try:
            collection_id = client.create_collection(plan.name, [r.item_id for r in adds])
            result.created = True
            result.added = len(adds)
            journal(None, "create", True, None)
            for r in adds:
                journal(r, "add", True, None)
            adds = []
        except JellyfinError as e:
            journal(None, "create", False, str(e))
            for r in adds:
                journal(r, "add", False, str(e))
            result.failed += 1 + len(adds)
            store.add_collection_actions(actions)
            return result

    for action, refs in (("add", adds), ("remove", list(plan.removes))):
        if not refs:
            continue
        try:
            ids = [r.item_id for r in refs]
            if action == "add":
                client.add_to_collection(collection_id, ids)
                result.added += len(refs)
            else:
                client.remove_from_collection(collection_id, ids)
                result.removed += len(refs)
            error = None
        except JellyfinError as e:
            error = str(e)
            result.failed += len(refs)
        for r in refs:
            journal(r, action, error is None, error)
    store.add_collection_actions(actions)
    return result
