"""GET-only Sonarr API client (writes arrive in V0.2 M4 with their own allowlist)."""

from typing import Any

import httpx
from pydantic import TypeAdapter, ValidationError

from jft.http import DEFAULT_TIMEOUT, readonly_client
from jft.sonarr.models import EpisodeFile, Series, SystemStatus, Tag


class SonarrError(Exception):
    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


class SonarrAuthError(SonarrError):
    """The instance rejected the API key (401)."""


class SonarrClient:
    def __init__(self, base_url: str, api_key: str, *, timeout: httpx.Timeout = DEFAULT_TIMEOUT):
        self.http = readonly_client(base_url, {"X-Api-Key": api_key}, timeout)

    def __enter__(self) -> "SonarrClient":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self.http.close()

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        try:
            response = self.http.get(path, params=params)
        except httpx.HTTPError as e:
            raise SonarrError(f"Sonarr: GET {path} failed: {e}") from e
        if response.status_code == 401:
            raise SonarrAuthError(f"Sonarr: GET {path} was rejected (401); check the API key", 401)
        if response.is_error:
            raise SonarrError(
                f"Sonarr: GET {path} returned {response.status_code}", response.status_code
            )
        try:
            return response.json()
        except ValueError as e:
            raise SonarrError(f"Sonarr: GET {path} did not return JSON") from e

    def _parse[T](self, model: type[T], data: Any, path: str) -> T:
        try:
            return TypeAdapter(model).validate_python(data)
        except ValidationError as e:
            raise SonarrError(f"Sonarr: unexpected response from {path}: {e}") from e

    def system_status(self) -> SystemStatus:
        path = "/api/v3/system/status"
        return self._parse(SystemStatus, self._get(path), path)

    def tags(self) -> dict[int, str]:
        path = "/api/v3/tag"
        return {t.id: t.label for t in self._parse(list[Tag], self._get(path), path)}

    def series(self) -> list[Series]:
        """Every series with per-season statistics. Not paged."""
        path = "/api/v3/series"
        return self._parse(list[Series], self._get(path), path)

    def episode_files(self, series_id: int) -> list[EpisodeFile]:
        """The files on disk for one series: size and import date per episode."""
        path = "/api/v3/episodefile"
        return self._parse(list[EpisodeFile], self._get(path, {"seriesId": series_id}), path)
