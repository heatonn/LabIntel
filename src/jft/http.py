"""
This thing builds the HTTP client. Will never write date unless tagging with explicit confirmation
"""

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import httpx

DEFAULT_TIMEOUT = httpx.Timeout(30.0, connect=10.0)

AllowWrite = Callable[[httpx.Request], bool]

log = logging.getLogger("jft.http")

# Seconds to wait before each retry of a GET that never reached the server (DNS failure,
# refused connection, timeout). Three retries span about 40 seconds: long enough to ride
# out a network blip, as on 28 Nov 2026 when a DNS dropout failed 81 users in one scan.
RETRY_DELAYS: tuple[float, ...] = (2.0, 10.0, 30.0)
# After this many requests in a row have used every retry, stop waiting: the server is
# down, not blipping, and each further request fails at once until one succeeds again.
GIVE_UP_AFTER = 3


def _sleep(seconds: float) -> None:  # a seam for the tests, which must not really wait
    time.sleep(seconds)


@dataclass
class RetryState:
    """Per-client memory of how the network has been behaving."""

    exhausted_in_a_row: int = 0


def get_with_retry(
    http: httpx.Client, path: str, params: dict[str, Any] | None, state: RetryState
) -> httpx.Response:
    """GET, retrying when the request never got an answer. Only GETs go through here: they
    are safe to repeat. An HTTP error status is an answer and is returned, not retried."""
    delays = RETRY_DELAYS if state.exhausted_in_a_row < GIVE_UP_AFTER else ()
    for attempt in range(len(delays) + 1):
        try:
            response = http.get(path, params=params)
        except httpx.TransportError as e:
            if attempt == len(delays):
                state.exhausted_in_a_row += 1
                raise
            log.warning("GET %s got no answer (%s); retrying in %.0f s", path, e, delays[attempt])
            _sleep(delays[attempt])
        else:
            state.exhausted_in_a_row = 0
            return response
    raise AssertionError("unreachable")  # the loop always returns or raises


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
