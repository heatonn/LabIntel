"""
This thing builds the HTTP client. Will never write date unless tagging with explicit confirmation
"""

from collections.abc import Callable

import httpx

DEFAULT_TIMEOUT = httpx.Timeout(30.0, connect=10.0)

AllowWrite = Callable[[httpx.Request], bool]


class ReadOnlyViolation(Exception):
    """Code tried to send a request the guard does not allow"""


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
    """A client that can only GET and cannot alter the server"""
    return guarded_client(base_url, headers, timeout, allow=None)


def guarded_client(
    base_url: str,
    headers: dict[str, str],
    timeout: httpx.Timeout = DEFAULT_TIMEOUT,
    *,
    allow: AllowWrite | None,
) -> httpx.Client:
    """Client that can only do allowed things"""
    return httpx.Client(
        base_url=base_url,
        headers=headers,
        timeout=timeout,
        event_hooks={"request": [_guard(allow)]},
    )
