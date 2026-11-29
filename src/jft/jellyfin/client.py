"""Jellyfin API client: GET-only, with one narrow exception for the Leaving Soon collection.

A Jellyfin API key has administrator rights, so read-only is enforced here, in code: every
request passes through a hook that rejects any method other than GET. Built with
`writable_collection="Leaving Soon"` (decision 0017), the client may additionally create a
collection of exactly that name and add or remove items in it: `POST /Collections`,
`POST /Collections/{id}/Items`, `DELETE /Collections/{id}/Items`, for an id this client
itself found or created under that name. Collection membership is metadata; no file, no
library item and no user data can be changed through these three requests.
"""

import re
from collections.abc import Iterator
from typing import Any

import httpx
from pydantic import TypeAdapter, ValidationError

from jft.http import DEFAULT_TIMEOUT, ReadOnlyViolation, RetryState, get_with_retry, guarded_client
from jft.jellyfin.models import ItemsPage, MovieItem, SystemInfo, User, VirtualFolder

__all__ = ["JellyfinAuthError", "JellyfinClient", "JellyfinError", "ReadOnlyViolation"]

DEFAULT_PAGE_SIZE = 200
DEFAULT_STATE_PAGE_SIZE = 1000
IDS_PER_REQUEST = 100
MOVIE_FIELDS = "Path,MediaSources,DateCreated,ProviderIds"
SERIES_FIELDS = "Path,DateCreated,ProviderIds,ChildCount"
EPISODE_FIELDS = "PremiereDate,DateCreated"
COLLECTION_ITEMS = re.compile(r"^/Collections/(?P<id>[A-Za-z0-9-]+)/Items$")


class JellyfinError(Exception):
    """A request failed or returned something the toolkit can't use."""

    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


class JellyfinAuthError(JellyfinError):
    """The server rejected the API key (401/403)."""


class JellyfinClient:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        page_size: int = DEFAULT_PAGE_SIZE,
        state_page_size: int = DEFAULT_STATE_PAGE_SIZE,
        timeout: httpx.Timeout = DEFAULT_TIMEOUT,
        writable_collection: str | None = None,
    ):
        self.page_size = page_size
        self.state_page_size = state_page_size
        self.writable_collection = writable_collection
        self._collection_ids: set[str] = set()  # ids found or created under that name
        self.retry = RetryState()  # GETs ride out short network blips
        allow = self._allow_write if writable_collection else None
        self.http = guarded_client(
            base_url, {"Authorization": f'MediaBrowser Token="{api_key}"'}, timeout, allow=allow
        )

    # -- the write allowlist (collection membership only) ---------------------------------

    def _allow_write(self, request: httpx.Request) -> bool:
        path = request.url.path
        params = request.url.params
        if request.content:
            return False  # every allowed write carries its arguments in the query string
        if request.method == "POST" and path == "/Collections":
            return set(params.keys()) <= {"name", "ids", "isLocked"} and (
                params.get("name") == self.writable_collection
            )
        m = COLLECTION_ITEMS.match(path)
        if m and request.method in ("POST", "DELETE"):
            return m.group("id") in self._collection_ids and set(params.keys()) == {"ids"}
        return False

    # -- plumbing ------------------------------------------------------------------------

    def __enter__(self) -> "JellyfinClient":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self.http.close()

    def _check(self, response: httpx.Response, what: str) -> Any:
        if response.status_code in (401, 403):
            raise JellyfinAuthError(
                f"{what} was rejected ({response.status_code}); check the API key",
                response.status_code,
            )
        if response.is_error:
            raise JellyfinError(f"{what} returned {response.status_code}", response.status_code)
        if not response.content:
            return None
        try:
            return response.json()
        except ValueError as e:
            raise JellyfinError(f"{what} did not return JSON") from e

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        try:
            response = get_with_retry(self.http, path, params, self.retry)
        except httpx.HTTPError as e:
            raise JellyfinError(f"GET {path} failed: {e}") from e
        return self._check(response, f"GET {path}")

    def _send(self, method: str, path: str, params: dict[str, Any]) -> Any:
        try:
            response = self.http.request(method, path, params=params)
        except httpx.HTTPError as e:
            raise JellyfinError(f"{method} {path} failed: {e}") from e
        return self._check(response, f"{method} {path}")

    def _parse[T](self, model: type[T], data: Any, path: str) -> T:
        try:
            return TypeAdapter(model).validate_python(data)
        except ValidationError as e:
            raise JellyfinError(f"Unexpected response shape from {path}: {e}") from e

    # -- reads -----------------------------------------------------------------------------

    def system_info(self) -> SystemInfo:
        return self._parse(SystemInfo, self._get("/System/Info"), "/System/Info")

    def users(self) -> list[User]:
        return self._parse(list[User], self._get("/Users"), "/Users")

    def virtual_folders(self) -> list[VirtualFolder]:
        path = "/Library/VirtualFolders"
        return self._parse(list[VirtualFolder], self._get(path), path)

    def _item_params(
        self, user_id: str, library_id: str, item_type: str, *, fields: str | None
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "userId": user_id,
            "parentId": library_id,
            "includeItemTypes": item_type,
            "recursive": "true",
            "enableUserData": "true",
            "enableImages": "false",
            "sortBy": "DateCreated,SortName",
            "sortOrder": "Ascending",
        }
        if fields:
            params["fields"] = fields
        return params

    def _movie_params(self, user_id: str, library_id: str, *, details: bool) -> dict[str, Any]:
        return self._item_params(
            user_id, library_id, "Movie", fields=MOVIE_FIELDS if details else None
        )

    def iter_items(
        self,
        user_id: str,
        library_id: str,
        item_type: str,
        *,
        fields: str | None = None,
        page_size: int | None = None,
    ) -> Iterator[ItemsPage]:
        """Yield pages of items of one type in one library, as seen by one user."""
        params = self._item_params(user_id, library_id, item_type, fields=fields)
        limit = page_size or (self.page_size if fields else self.state_page_size)
        start = 0
        while True:
            page_params = {**params, "startIndex": start, "limit": limit}
            page = self._parse(ItemsPage, self._get("/Items", page_params), "/Items")
            yield page
            start += len(page.items)
            if not page.items or start >= page.total_record_count:
                return

    def iter_movies(
        self, user_id: str, library_id: str, *, details: bool = True
    ) -> Iterator[ItemsPage]:
        """Pages of movies in one library; see iter_items. details=False is the light form."""
        return self.iter_items(
            user_id, library_id, "Movie", fields=MOVIE_FIELDS if details else None
        )

    def items_by_id(
        self, user_id: str, library_id: str, ids: list[str], item_type: str, fields: str | None
    ) -> list[MovieItem]:
        """Fetch specific items with details, as seen by one user, 100 ids per request."""
        found: list[MovieItem] = []
        for i in range(0, len(ids), IDS_PER_REQUEST):
            params = {
                **self._item_params(user_id, library_id, item_type, fields=fields),
                "ids": ",".join(ids[i : i + IDS_PER_REQUEST]),
            }
            page = self._parse(ItemsPage, self._get("/Items", params), "/Items")
            found.extend(page.items)
        return found

    def movies_by_id(self, user_id: str, library_id: str, ids: list[str]) -> list[MovieItem]:
        """Fetch full details for specific movies, as seen by one user."""
        return self.items_by_id(user_id, library_id, ids, "Movie", MOVIE_FIELDS)

    def liked_items(self, user_id: str) -> list[MovieItem]:
        """The movies, series, seasons and episodes a user has "liked".

        Jellyfin has no watchlist of its own; the Jellyfin Enhanced plugin on this server
        stores one as the per-user Likes flag, which the `filters=Likes` query returns
        (decision 0019). Ids, names and types only.
        """
        found: list[MovieItem] = []
        start = 0
        while True:
            params = {
                "userId": user_id,
                "filters": "Likes",
                "recursive": "true",
                "includeItemTypes": "Movie,Series,Season,Episode",
                "enableUserData": "false",
                "enableImages": "false",
                "startIndex": start,
                "limit": self.state_page_size,
            }
            page = self._parse(ItemsPage, self._get("/Items", params), "/Items")
            found.extend(page.items)
            start += len(page.items)
            if not page.items or start >= page.total_record_count:
                return found

    # -- collections (reads work on any client; writes only with writable_collection) -------

    def find_collection(self, name: str) -> str | None:
        """The id of the collection called exactly `name`, or None. Remembers it as writable
        when the client was built for that name.

        Lists every collection and matches the name itself: Jellyfin's `searchTerm` missed
        the real server's collection on the first run (decision 0017).
        """
        start = 0
        while True:
            params = {
                "includeItemTypes": "BoxSet",
                "recursive": "true",
                "enableImages": "false",
                "startIndex": start,
                "limit": self.state_page_size,
            }
            page = self._parse(ItemsPage, self._get("/Items", params), "/Items")
            for item in page.items:
                if item.name == name:
                    if name == self.writable_collection:
                        self._collection_ids.add(item.id)
                    return item.id
            start += len(page.items)
            if not page.items or start >= page.total_record_count:
                return None

    def admin_user_id(self) -> str:
        """An administrator's id: Jellyfin lists a collection's members only for a user."""
        for user in self.users():
            if user.policy.is_administrator:
                return user.id
        raise JellyfinError("no administrator user found to read collections with")

    def collection_items(self, collection_id: str, user_id: str) -> list[MovieItem]:
        """Every item in a collection (any type), as seen by `user_id`, 1,000 per page.
        Without a user Jellyfin answers with no children at all."""
        found: list[MovieItem] = []
        start = 0
        while True:
            params = {
                "parentId": collection_id,
                "userId": user_id,
                "enableImages": "false",
                "startIndex": start,
                "limit": self.state_page_size,
            }
            page = self._parse(ItemsPage, self._get("/Items", params), "/Items")
            found.extend(page.items)
            start += len(page.items)
            if not page.items or start >= page.total_record_count:
                return found

    def create_collection(self, name: str, ids: list[str]) -> str:
        """Create the collection with its first items; returns its id."""
        params: dict[str, Any] = {"name": name, "isLocked": "false"}
        if ids:
            params["ids"] = ",".join(ids[:IDS_PER_REQUEST])
        data = self._send("POST", "/Collections", params)
        if not isinstance(data, dict) or not data.get("Id"):
            raise JellyfinError("POST /Collections did not return a collection id")
        collection_id = str(data["Id"])
        self._collection_ids.add(collection_id)
        rest = ids[IDS_PER_REQUEST:]
        if rest:
            self.add_to_collection(collection_id, rest)
        return collection_id

    def add_to_collection(self, collection_id: str, ids: list[str]) -> None:
        for i in range(0, len(ids), IDS_PER_REQUEST):
            chunk = ids[i : i + IDS_PER_REQUEST]
            self._send("POST", f"/Collections/{collection_id}/Items", {"ids": ",".join(chunk)})

    def remove_from_collection(self, collection_id: str, ids: list[str]) -> None:
        for i in range(0, len(ids), IDS_PER_REQUEST):
            chunk = ids[i : i + IDS_PER_REQUEST]
            self._send("DELETE", f"/Collections/{collection_id}/Items", {"ids": ",".join(chunk)})


def collect_movies(pages: Iterator[ItemsPage]) -> tuple[list[MovieItem], int]:
    """Drain iter_movies(); return unique items and the last reported total."""
    seen: dict[str, MovieItem] = {}
    total = 0
    for page in pages:
        total = page.total_record_count
        for item in page.items:
            seen.setdefault(item.id, item)
    return list(seen.values()), total
