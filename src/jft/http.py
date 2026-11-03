"""The one place that builds HTTP clients, so every connector gets the same write guard.

Every external service the toolkit talks to (Jellyfin, Radarr) hands out keys with more
power than the toolkit needs. The guarantee is enforced here: a client refuses to send any
request that is not a GET unless an explicit allow function approves it. Jellyfin's client
never passes one. Radarr's passes one that admits exactly the tag operations
(decision 0005); everything else is refused before it reaches the network.
"""

from collections.abc import Callable

import httpx

DEFAULT_TIMEOUT = httpx.Timeout(30.0, connect=10.0)

AllowWrite = Callable[[httpx.Request], bool]


class ReadOnlyViolation(Exception):
    """Code tried to send a request the guard does not allow. A bug, never expected at runtime."""


def _guard(allow: AllowWrite | None) -> Callable[[httpx.Request], None]:
    def hook(request: httpx.Request) -> None:
        if request.method == "GET":
            return
        if allow is not None and allow(request):
            return
        raise ReadOnlyViolation(
            f"Refusing {request.method} {request.url.path}: not on this client's allowlist"
        )

    return hook


def readonly_client(
    base_url: str, headers: dict[str, str], timeout: httpx.Timeout = DEFAULT_TIMEOUT
) -> httpx.Client:
    """A client that can only GET."""
    return guarded_client(base_url, headers, timeout, allow=None)


def guarded_client(
    base_url: str,
    headers: dict[str, str],
    timeout: httpx.Timeout = DEFAULT_TIMEOUT,
    *,
    allow: AllowWrite | None,
) -> httpx.Client:
    """A client that can GET, plus whatever `allow` approves. `allow=None` means GET only."""
    return httpx.Client(
        base_url=base_url,
        headers=headers,
        timeout=timeout,
        event_hooks={"request": [_guard(allow)]},
    )
