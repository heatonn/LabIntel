"""The one place that builds HTTP clients, so every connector gets the same read-only guard.

Every external service the toolkit talks to (Jellyfin, Radarr) hands out keys with more
power than reading needs. The guarantee that the toolkit changes nothing is enforced
here: the client refuses to send any request whose method is not GET.
"""

import httpx

DEFAULT_TIMEOUT = httpx.Timeout(30.0, connect=10.0)


class ReadOnlyViolation(Exception):
    """Code tried to send a non-GET request. A bug, never an expected runtime error."""


def _require_get(request: httpx.Request) -> None:
    if request.method != "GET":
        raise ReadOnlyViolation(f"Refusing {request.method} {request.url.path}: client is GET-only")


def readonly_client(
    base_url: str, headers: dict[str, str], timeout: httpx.Timeout = DEFAULT_TIMEOUT
) -> httpx.Client:
    return httpx.Client(
        base_url=base_url,
        headers=headers,
        timeout=timeout,
        event_hooks={"request": [_require_get]},
    )
