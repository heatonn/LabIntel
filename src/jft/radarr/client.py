"""GET-only Radarr API client. One instance per Radarr (you have HD and 4K)."""

from typing import Any

import httpx
from pydantic import TypeAdapter, ValidationError

from jft.http import DEFAULT_TIMEOUT, readonly_client
from jft.radarr.models import Movie, SystemStatus, Tag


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
    ):
        self.name = name  # "hd" or "4k": which instance this is
        self.http = readonly_client(base_url, {"X-Api-Key": api_key}, timeout)

    def __enter__(self) -> "RadarrClient":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self.http.close()

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        try:
            response = self.http.get(path, params=params)
        except httpx.HTTPError as e:
            raise RadarrError(f"Radarr {self.name}: GET {path} failed: {e}") from e
        if response.status_code == 401:
            raise RadarrAuthError(
                f"Radarr {self.name}: GET {path} was rejected (401); check the API key", 401
            )
        if response.is_error:
            raise RadarrError(
                f"Radarr {self.name}: GET {path} returned {response.status_code}",
                response.status_code,
            )
        try:
            return response.json()
        except ValueError as e:
            raise RadarrError(f"Radarr {self.name}: GET {path} did not return JSON") from e

    def _parse[T](self, model: type[T], data: Any, path: str) -> T:
        try:
            return TypeAdapter(model).validate_python(data)
        except ValidationError as e:
            raise RadarrError(f"Radarr {self.name}: unexpected response from {path}: {e}") from e

    def system_status(self) -> SystemStatus:
        path = "/api/v3/system/status"
        return self._parse(SystemStatus, self._get(path), path)

    def movies(self) -> list[Movie]:
        """Every movie Radarr knows about, with its file if it has one. Not paged."""
        path = "/api/v3/movie"
        return self._parse(list[Movie], self._get(path), path)

    def tags(self) -> dict[int, str]:
        """Tag id -> label. Movies carry only the ids."""
        path = "/api/v3/tag"
        return {t.id: t.label for t in self._parse(list[Tag], self._get(path), path)}
