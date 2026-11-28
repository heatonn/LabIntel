"""Decision 0018: GETs ride out short network blips; a dead server is given up on quickly."""

import httpx
import pytest
import respx

from conftest import API_KEY, BASE_URL, load_fixture
from jft.http import GIVE_UP_AFTER, RETRY_DELAYS
from jft.jellyfin.client import JellyfinClient, JellyfinError

DNS = httpx.ConnectError("[Errno 11001] getaddrinfo failed")


def info() -> httpx.Response:
    return httpx.Response(200, json=load_fixture("system_info.json"))


def test_a_blip_is_retried_and_the_request_succeeds(no_retry_sleep):
    with respx.mock(base_url=BASE_URL) as router:
        route = router.get("/System/Info").mock(side_effect=[DNS, DNS, info()])
        with JellyfinClient(BASE_URL, API_KEY) as client:
            assert client.system_info().version == "10.11.0"
            assert client.retry.exhausted_in_a_row == 0
    assert route.call_count == 3 and no_retry_sleep == list(RETRY_DELAYS[:2])


def test_an_outage_longer_than_the_retries_fails_with_the_original_error(no_retry_sleep):
    with respx.mock(base_url=BASE_URL) as router:
        route = router.get("/System/Info").mock(side_effect=DNS)
        with (
            JellyfinClient(BASE_URL, API_KEY) as client,
            pytest.raises(JellyfinError, match="getaddrinfo failed"),
        ):
            client.system_info()
    assert route.call_count == len(RETRY_DELAYS) + 1 and no_retry_sleep == list(RETRY_DELAYS)


def test_a_dead_server_stops_being_waited_on_and_a_success_resets_it(no_retry_sleep):
    with respx.mock(base_url=BASE_URL) as router:
        route = router.get("/System/Info").mock(side_effect=DNS)
        with JellyfinClient(BASE_URL, API_KEY) as client:
            for _ in range(GIVE_UP_AFTER):
                with pytest.raises(JellyfinError):
                    client.system_info()
            waited, calls = len(no_retry_sleep), route.call_count
            with pytest.raises(JellyfinError):
                client.system_info()  # the circuit is open: one try, no waiting
            assert route.call_count == calls + 1 and len(no_retry_sleep) == waited
            route.mock(side_effect=[info(), DNS, info()])
            assert client.system_info().version == "10.11.0"  # back: the circuit closes
            assert client.system_info().version == "10.11.0"  # and blips are retried again
    assert len(no_retry_sleep) == waited + 1


def test_an_http_error_is_an_answer_and_is_not_retried(no_retry_sleep):
    with respx.mock(base_url=BASE_URL) as router:
        route = router.get("/System/Info").mock(return_value=httpx.Response(500))
        with JellyfinClient(BASE_URL, API_KEY) as client, pytest.raises(JellyfinError):
            client.system_info()
    assert route.call_count == 1 and no_retry_sleep == []


def test_writes_are_never_retried(no_retry_sleep):
    with respx.mock(base_url=BASE_URL) as router:
        route = router.post("/Collections").mock(side_effect=DNS)
        with (
            JellyfinClient(BASE_URL, API_KEY, writable_collection="Leaving Soon") as client,
            pytest.raises(JellyfinError),
        ):
            client.create_collection("Leaving Soon", ["m1"])
    assert route.call_count == 1 and no_retry_sleep == []
