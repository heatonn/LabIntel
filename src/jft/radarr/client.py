"""Radarr API client. One instance per Radarr (you have HD and 4K).

Read-only by default. Constructed with `writable_tags`, it may also create those tags and
add or remove them on movies, and nothing else: the allow function below admits exactly
`POST /api/v3/tag` with a label from the set, and `PUT /api/v3/movie/editor` whose body is
only `movieIds`, `tags` (ids of those labels) and `applyTags` add/remove. Any other write is
refused before it is sent (decision 0005).
"""

import json
from typing import Any

import httpx
from pydantic import TypeAdapter, ValidationError

from jft.http import DEFAULT_TIMEOUT, RetryState, get_with_retry, guarded_client
from jft.radarr.models import Movie, SystemStatus, Tag

EDITOR_KEYS = {"movieIds", "tags", "applyTags"}
EDITOR_ACTIONS = {"add", "remove"}


class RadarrError(Exception):
    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


class RadarrAuthError(RadarrError):
    """The instance rejected the API key (401)."""


class RadarrClient:
    def __init__(
        self,
        name: str,
        base_url: str,
        api_key: str,
        *,
        timeout: httpx.Timeout = DEFAULT_TIMEOUT,
        writable_tags: frozenset[str] | set[str] | None = None,
    ):
        self.name = name  # "hd" or "4k": which instance this is
        self.writable_tags = frozenset(writable_tags) if writable_tags else frozenset()
        self._writable_tag_ids: set[int] = set()  # learned from tags() / create_tag()
        self.retry = RetryState()  # GETs ride out short network blips
        allow = self._allow_write if self.writable_tags else None
        self.http = guarded_client(base_url, {"X-Api-Key": api_key}, timeout, allow=allow)

    # -- the write allowlist -----------------------------------------------------------

    def _allow_write(self, request: httpx.Request) -> bool:
        path = request.url.path
        try:
            body = json.loads(request.content or b"null")
        except ValueError:
            return False
        if request.method == "POST" and path.endswith("/api/v3/tag"):
            return (
                isinstance(body, dict)
                and set(body) == {"label"}
                and body["label"] in self.writable_tags
            )
        if request.method == "PUT" and path.endswith("/api/v3/movie/editor"):
            return (
                isinstance(body, dict)
                and set(body) == EDITOR_KEYS
                and body["applyTags"] in EDITOR_ACTIONS
                and isinstance(body["movieIds"], list)
                and all(isinstance(i, int) for i in body["movieIds"])
                and isinstance(body["tags"], list)
                and body["tags"]
                and all(isinstance(t, int) and t in self._writable_tag_ids for t in body["tags"])
            )
        return False

    # -- plumbing ------------------------------------------------------------------------

    def __enter__(self) -> "RadarrClient":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self.http.close()

    def _check(self, response: httpx.Response, what: str) -> Any:
        if response.status_code == 401:
            raise RadarrAuthError(
                f"Radarr {self.name}: {what} was rejected (401); check the API key", 401
            )
        if response.is_error:
            raise RadarrError(
                f"Radarr {self.name}: {what} returned {response.status_code}",
                response.status_code,
            )
        if not response.content:
            return None
        try:
            return response.json()
        except ValueError as e:
            raise RadarrError(f"Radarr {self.name}: {what} did not return JSON") from e

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        try:
            response = get_with_retry(self.http, path, params, self.retry)
        except httpx.HTTPError as e:
            raise RadarrError(f"Radarr {self.name}: GET {path} failed: {e}") from e
        return self._check(response, f"GET {path}")

    def _send(self, method: str, path: str, body: Any) -> Any:
        try:
            response = self.http.request(method, path, json=body)
        except httpx.HTTPError as e:
            raise RadarrError(f"Radarr {self.name}: {method} {path} failed: {e}") from e
        return self._check(response, f"{method} {path}")

    def _parse[T](self, model: type[T], data: Any, path: str) -> T:
        try:
            return TypeAdapter(model).validate_python(data)
        except ValidationError as e:
            raise RadarrError(f"Radarr {self.name}: unexpected response from {path}: {e}") from e

    # -- reads -----------------------------------------------------------------------------

    def system_status(self) -> SystemStatus:
        path = "/api/v3/system/status"
        return self._parse(SystemStatus, self._get(path), path)

    def movies(self) -> list[Movie]:
        """Every movie Radarr knows about, with its file if it has one. Not paged."""
        path = "/api/v3/movie"
        return self._parse(list[Movie], self._get(path), path)

    def tags(self) -> dict[int, str]:
        """Tag id -> label. Movies carry only the ids. Also learns which ids are writable."""
        path = "/api/v3/tag"
        found = {t.id: t.label for t in self._parse(list[Tag], self._get(path), path)}
        self._writable_tag_ids = {i for i, label in found.items() if label in self.writable_tags}
        return found

    # -- writes (only with writable_tags) ---------------------------------------------------

    def ensure_tag(self, label: str) -> int:
        """Return the tag's id, creating the tag if the instance does not have it."""
        for tag_id, existing in self.tags().items():
            if existing == label:
                return tag_id
        created = self._parse(
            Tag, self._send("POST", "/api/v3/tag", {"label": label}), "/api/v3/tag"
        )
        self._writable_tag_ids.add(created.id)
        return created.id

    def apply_tag(self, movie_ids: list[int], tag_id: int, action: str) -> None:
        """Add or remove one tag on a list of movies in one call."""
        if action not in EDITOR_ACTIONS:
            raise ValueError(f"action must be add or remove, not {action!r}")
        if not movie_ids:
            return
        self._send(
            "PUT",
            "/api/v3/movie/editor",
            {"movieIds": list(movie_ids), "tags": [tag_id], "applyTags": action},
        )
