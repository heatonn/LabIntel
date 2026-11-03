"""GET-only Jellyfin API client.

A Jellyfin API key has administrator rights, so read-only is enforced here, in code:
every request passes through a hook that rejects any method other than GET.
"""

from collections.abc import Iterator
from typing import Any

import httpx
from pydantic import TypeAdapter, ValidationError

from jft.jellyfin.models import ItemsPage, MovieItem, SystemInfo, User, VirtualFolder

DEFAULT_PAGE_SIZE = 200
DEFAULT_STATE_PAGE_SIZE = 1000
IDS_PER_REQUEST = 100
DEFAULT_TIMEOUT = httpx.Timeout(30.0, connect=10.0)
MOVIE_FIELDS = "Path,MediaSources,DateCreated,ProviderIds"


class JellyfinError(Exception):
    """A request failed or returned something the toolkit can't use."""

    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


class JellyfinAuthError(JellyfinError):
    """The server rejected the API key (401/403)."""


class ReadOnlyViolation(JellyfinError):
    """Code tried to send a non-GET request."""


def _require_get(request: httpx.Request) -> None:
    if request.method != "GET":
        raise ReadOnlyViolation(f"Refusing {request.method} {request.url.path}: client is GET-only")


class JellyfinClient:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        page_size: int = DEFAULT_PAGE_SIZE,
        state_page_size: int = DEFAULT_STATE_PAGE_SIZE,
        timeout: httpx.Timeout = DEFAULT_TIMEOUT,
    ):
        self.page_size = page_size
        self.state_page_size = state_page_size
        self.http = httpx.Client(
            base_url=base_url,
            headers={"Authorization": f'MediaBrowser Token="{api_key}"'},
            timeout=timeout,
            event_hooks={"request": [_require_get]},
        )

    def __enter__(self) -> "JellyfinClient":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self.http.close()

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        try:
            response = self.http.get(path, params=params)
        except httpx.HTTPError as e:
            raise JellyfinError(f"GET {path} failed: {e}") from e

        if response.status_code in (401, 403):
            raise JellyfinAuthError(
                f"GET {path} was rejected ({response.status_code}); check the API key",
                response.status_code,
            )
        if response.is_error:
            raise JellyfinError(f"GET {path} returned {response.status_code}", response.status_code)
        try:
            return response.json()
        except ValueError as e:
            raise JellyfinError(f"GET {path} did not return JSON") from e

    def _parse[T](self, model: type[T], data: Any, path: str) -> T:
        try:
            return TypeAdapter(model).validate_python(data)
        except ValidationError as e:
            raise JellyfinError(f"Unexpected response shape from {path}: {e}") from e

    def system_info(self) -> SystemInfo:
        return self._parse(SystemInfo, self._get("/System/Info"), "/System/Info")

    def users(self) -> list[User]:
        return self._parse(list[User], self._get("/Users"), "/Users")

    def virtual_folders(self) -> list[VirtualFolder]:
        path = "/Library/VirtualFolders"
        return self._parse(list[VirtualFolder], self._get(path), path)

    def _movie_params(self, user_id: str, library_id: str, *, details: bool) -> dict[str, Any]:
        params: dict[str, Any] = {
            "userId": user_id,
            "parentId": library_id,
            "includeItemTypes": "Movie",
            "recursive": "true",
            "enableUserData": "true",
            "enableImages": "false",
            "sortBy": "DateCreated,SortName",
            "sortOrder": "Ascending",
        }
        if details:
            params["fields"] = MOVIE_FIELDS
        return params

    def iter_movies(
        self, user_id: str, library_id: str, *, details: bool = True
    ) -> Iterator[ItemsPage]:
        """Yield pages of movies in one library, as seen by one user (always includes UserData).

        With details=False, only IDs, names and UserData come back. File and stream details
        are the same for every user, so a scan fetches them once and uses this lighter form
        for everyone else, with larger pages.

        Sorted by creation date so items added mid-scan land at the end rather than shifting
        earlier pages. Callers should still dedupe by item ID and compare against
        total_record_count.
        """
        params = self._movie_params(user_id, library_id, details=details)
        limit = self.page_size if details else self.state_page_size
        start = 0
        while True:
            page_params = {**params, "startIndex": start, "limit": limit}
            page = self._parse(ItemsPage, self._get("/Items", page_params), "/Items")
            yield page
            start += len(page.items)
            if not page.items or start >= page.total_record_count:
                return

    def movies_by_id(self, user_id: str, library_id: str, ids: list[str]) -> list[MovieItem]:
        """Fetch full details for specific movies, as seen by one user."""
        found: list[MovieItem] = []
        for i in range(0, len(ids), IDS_PER_REQUEST):
            params = {
                **self._movie_params(user_id, library_id, details=True),
                "ids": ",".join(ids[i : i + IDS_PER_REQUEST]),
            }
            page = self._parse(ItemsPage, self._get("/Items", params), "/Items")
            found.extend(page.items)
        return found


def collect_movies(pages: Iterator[ItemsPage]) -> tuple[list[MovieItem], int]:
    """Drain iter_movies(); return unique items and the last reported total."""
    seen: dict[str, MovieItem] = {}
    total = 0
    for page in pages:
        total = page.total_record_count
        for item in page.items:
            seen.setdefault(item.id, item)
    return list(seen.values()), total
