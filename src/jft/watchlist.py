"""Fetch every user's watchlist from Jellyfin (decision 0019).

One light request per user. A user whose request fails is listed in `failed_users` and
keeps the watchlist rows of the previous scan: a watchlist only ever *protects*, so stale
is the safe direction and a failure here does not make the scan partial.
"""

from collections.abc import Callable
from datetime import UTC, datetime

from pydantic import BaseModel, Field

from jft.jellyfin.client import JellyfinClient, JellyfinError
from jft.scan import UserRecord


class WatchlistRecord(BaseModel):
    user_id: str  # Jellyfin user id
    item_id: str  # Jellyfin item id: a movie, series, season or episode
    item_type: str | None
    title: str


class WatchlistSnapshot(BaseModel):
    fetched_at: datetime
    fetched_users: list[str] = Field(default_factory=list)  # ids whose request succeeded
    failed_users: list[str] = Field(default_factory=list)
    items: list[WatchlistRecord] = Field(default_factory=list)


def fetch_watchlists(
    client: JellyfinClient,
    users: list[UserRecord],
    progress: Callable[[str], None] | None = None,
) -> WatchlistSnapshot:
    snap = WatchlistSnapshot(fetched_at=datetime.now(UTC))
    for user in users:
        if user.is_disabled:
            continue
        try:
            items = client.liked_items(user.jellyfin_id)
        except JellyfinError as e:
            snap.failed_users.append(user.jellyfin_id)
            if progress:
                progress(f"Watchlist of {user.name}: FAILED - {e}")
            continue
        snap.fetched_users.append(user.jellyfin_id)
        snap.items.extend(
            WatchlistRecord(user_id=user.jellyfin_id, item_id=i.id, item_type=i.type, title=i.name)
            for i in items
        )
    if progress:
        with_items = len({r.user_id for r in snap.items})
        progress(
            f"Watchlists: {len(snap.items)} items across {with_items} of "
            f"{len(snap.fetched_users)} users"
            + (f"; {len(snap.failed_users)} failed" if snap.failed_users else "")
        )
    return snap
