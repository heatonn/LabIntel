"""Sonarr API client: GET-only by default, with a narrow write allowlist for V0.2 M4.

Constructed with `writable_tags`, the client may also (decision 0014):

- `POST /api/v3/tag` with a label from that set (create the `deletion` tag if missing);
- `PUT /api/v3/series/{id}` with a body that is the series exactly as this client last
  fetched it, differing only in `seasons[].monitored` and in `tags`, where the tag ids that
  changed are all ids of writable labels.

Everything else is refused before it reaches the network. Sonarr's own UI toggles a season
the same way (the full series object back with the flag flipped), so the server-side
behaviour is the one the owner already relies on: unmonitoring stops upgrades and grabs for
that season and nothing else; files are never touched.
"""

import copy
import json
from typing import Any

import httpx
from pydantic import TypeAdapter, ValidationError

from jft.http import DEFAULT_TIMEOUT, RetryState, get_with_retry, guarded_client
from jft.sonarr.models import EpisodeFile, Series, SystemStatus, Tag


class SonarrError(Exception):
    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


class SonarrAuthError(SonarrError):
    """The instance rejected the API key (401)."""


def differs_only_in_monitoring_and_tags(original: dict, body: dict) -> bool:
    """True when `body` is `original` with at most `seasons[].monitored` and `tags` changed."""
    if not isinstance(body, dict) or set(body) != set(original):
        return False
    for key, value in original.items():
        if key in ("seasons", "tags"):
            continue
        if body[key] != value:
            return False
    seasons_a, seasons_b = original.get("seasons", []), body.get("seasons", [])
    if not isinstance(seasons_b, list) or len(seasons_a) != len(seasons_b):
        return False
    for a, b in zip(seasons_a, seasons_b, strict=True):
        if not isinstance(b, dict) or set(a) != set(b):
            return False
        if any(a[k] != b[k] for k in a if k != "monitored"):
            return False
        if not isinstance(b.get("monitored"), bool):
            return False
    tags = body.get("tags", [])
    return isinstance(tags, list) and all(isinstance(t, int) for t in tags)


class SonarrClient:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        timeout: httpx.Timeout = DEFAULT_TIMEOUT,
        writable_tags: frozenset[str] | set[str] | None = None,
    ):
        self.writable_tags = frozenset(writable_tags) if writable_tags else frozenset()
        self._writable_tag_ids: set[int] = set()
        self._raw_series: dict[int, dict] = {}  # id -> the series exactly as last fetched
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
        if request.method == "PUT" and "/api/v3/series/" in path:
            tail = path.rsplit("/", 1)[-1]
            if not tail.isdigit() or not isinstance(body, dict) or body.get("id") != int(tail):
                return False
            original = self._raw_series.get(int(tail))
            if original is None or not differs_only_in_monitoring_and_tags(original, body):
                return False
            changed = set(original.get("tags", [])) ^ set(body.get("tags", []))
            return changed <= self._writable_tag_ids
        return False

    # -- plumbing ------------------------------------------------------------------------

    def __enter__(self) -> "SonarrClient":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self.http.close()

    def _check(self, response: httpx.Response, what: str) -> Any:
        if response.status_code == 401:
            raise SonarrAuthError(f"Sonarr: {what} was rejected (401); check the API key", 401)
        if response.is_error:
            raise SonarrError(
                f"Sonarr: {what} returned {response.status_code}", response.status_code
            )
        if not response.content:
            return None
        try:
            return response.json()
        except ValueError as e:
            raise SonarrError(f"Sonarr: {what} did not return JSON") from e

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        try:
            response = get_with_retry(self.http, path, params, self.retry)
        except httpx.HTTPError as e:
            raise SonarrError(f"Sonarr: GET {path} failed: {e}") from e
        return self._check(response, f"GET {path}")

    def _send(self, method: str, path: str, body: Any) -> Any:
        try:
            response = self.http.request(method, path, json=body)
        except httpx.HTTPError as e:
            raise SonarrError(f"Sonarr: {method} {path} failed: {e}") from e
        return self._check(response, f"{method} {path}")

    def _parse[T](self, model: type[T], data: Any, path: str) -> T:
        try:
            return TypeAdapter(model).validate_python(data)
        except ValidationError as e:
            raise SonarrError(f"Sonarr: unexpected response from {path}: {e}") from e

    # -- reads -----------------------------------------------------------------------------

    def system_status(self) -> SystemStatus:
        path = "/api/v3/system/status"
        return self._parse(SystemStatus, self._get(path), path)

    def tags(self) -> dict[int, str]:
        """Tag id -> label. Also learns which ids are writable."""
        path = "/api/v3/tag"
        found = {t.id: t.label for t in self._parse(list[Tag], self._get(path), path)}
        self._writable_tag_ids = {i for i, label in found.items() if label in self.writable_tags}
        return found

    def series_raw(self) -> list[dict]:
        """Every series as raw JSON, remembered so a later PUT can be checked against it."""
        path = "/api/v3/series"
        data = self._get(path)
        if not isinstance(data, list):
            raise SonarrError(f"Sonarr: unexpected response from {path}")
        self._raw_series = {
            s["id"]: copy.deepcopy(s) for s in data if isinstance(s, dict) and "id" in s
        }
        return data

    def raw_series(self, series_id: int) -> dict | None:
        """A copy of one series as last fetched, or None if it was not in that fetch."""
        raw = self._raw_series.get(series_id)
        return copy.deepcopy(raw) if raw is not None else None

    def series(self) -> list[Series]:
        """Every series with per-season statistics. Not paged."""
        path = "/api/v3/series"
        return self._parse(list[Series], self.series_raw(), path)

    def episode_files(self, series_id: int) -> list[EpisodeFile]:
        """The files on disk for one series: size and import date per episode."""
        path = "/api/v3/episodefile"
        return self._parse(list[EpisodeFile], self._get(path, {"seriesId": series_id}), path)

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

    def update_series(self, body: dict) -> None:
        """PUT one series back with only season monitoring and tags changed."""
        self._send("PUT", f"/api/v3/series/{body['id']}", body)
        self._raw_series[body["id"]] = copy.deepcopy(body)
