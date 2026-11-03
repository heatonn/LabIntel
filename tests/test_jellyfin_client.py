import httpx
import pytest
import respx

from conftest import API_KEY, BASE_URL, load_fixture, movie_item
from jft.jellyfin.client import (
    JellyfinAuthError,
    JellyfinClient,
    JellyfinError,
    ReadOnlyViolation,
    collect_movies,
)
from jft.jellyfin.models import MovieItem


def make_client(page_size: int = 200) -> JellyfinClient:
    return JellyfinClient(BASE_URL, API_KEY, page_size=page_size)


def test_sends_api_key_in_authorization_header(fake_jellyfin):
    with make_client() as client:
        client.system_info()
    request = fake_jellyfin.router.calls.last.request
    assert request.headers["Authorization"] == f'MediaBrowser Token="{API_KEY}"'


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH"])
def test_non_get_requests_are_refused_before_sending(fake_jellyfin, method):
    with make_client() as client, pytest.raises(ReadOnlyViolation):
        client.http.request(method, "/Items")
    assert fake_jellyfin.router.calls.call_count == 0


def test_system_info(fake_jellyfin):
    with make_client() as client:
        info = client.system_info()
    assert info.server_name == "test-jellyfin"
    assert info.version == "10.11.0"


def test_user_library_access_comes_from_policy(fake_jellyfin):
    with make_client() as client:
        users = {u.id: u for u in client.users()}
    assert users["u-admin"].can_access("lib-4k")
    assert users["u-family"].can_access("lib-movies")
    assert not users["u-family"].can_access("lib-4k")
    assert not users["u-kids"].can_access("lib-movies")
    assert users["u-kids"].policy.is_disabled


def test_movie_item_fixture_parses():
    item = MovieItem.model_validate(load_fixture("movie_item.json"))
    assert item.media_sources[0].size == 19_756_849_152
    assert item.media_sources[0].media_streams[0].codec == "hevc"
    assert item.user_data.play_count == 2
    assert item.user_data.last_played_date == "2025-11-02T20:14:07.1234567Z"


def test_pages_through_all_items(fake_jellyfin):
    fake_jellyfin.items[("u-admin", "lib-movies")] = [movie_item(f"m{i}") for i in range(450)]
    with make_client(page_size=200) as client:
        items, total = collect_movies(client.iter_movies("u-admin", "lib-movies"))
    assert len(items) == 450
    assert total == 450
    assert fake_jellyfin.items_route.call_count == 3


def test_paging_stops_when_server_runs_out_early(fake_jellyfin):
    key = ("u-admin", "lib-movies")
    fake_jellyfin.items[key] = [movie_item(f"m{i}") for i in range(450)]
    fake_jellyfin.reported_totals[key] = 500
    with make_client(page_size=200) as client:
        items, total = collect_movies(client.iter_movies(*key))
    assert len(items) == 450
    assert total == 500
    assert fake_jellyfin.items_route.call_count == 4


def test_duplicate_items_across_pages_are_collapsed(fake_jellyfin):
    key = ("u-admin", "lib-movies")
    fake_jellyfin.items[key] = [movie_item("m1"), movie_item("m2"), movie_item("m2")]
    with make_client(page_size=2) as client:
        items, total = collect_movies(client.iter_movies(*key))
    assert [i.id for i in items] == ["m1", "m2"]
    assert total == 3


@pytest.mark.parametrize("status", [401, 403])
def test_rejected_key_raises_auth_error(fake_jellyfin, status):
    fake_jellyfin.item_failures[("u-admin", "lib-movies")] = status
    with make_client() as client, pytest.raises(JellyfinAuthError):
        list(client.iter_movies("u-admin", "lib-movies"))


def test_server_error_raises_with_status(fake_jellyfin):
    fake_jellyfin.item_failures[("u-admin", "lib-movies")] = 500
    with make_client() as client, pytest.raises(JellyfinError) as exc:
        list(client.iter_movies("u-admin", "lib-movies"))
    assert exc.value.status_code == 500


def test_connection_error_becomes_jellyfin_error():
    with respx.mock(base_url=BASE_URL) as router:
        router.get("/System/Info").mock(side_effect=httpx.ConnectError("refused"))
        with make_client() as client, pytest.raises(JellyfinError, match="refused"):
            client.system_info()


@pytest.mark.parametrize("base", ["http://nas.test/jellyfin", "http://nas.test/jellyfin/"])
def test_base_url_with_subpath(base):
    with respx.mock(base_url="http://nas.test/jellyfin") as router:
        router.get("/System/Info").respond(json=load_fixture("system_info.json"))
        with JellyfinClient(base, API_KEY) as client:
            assert client.system_info().version == "10.11.0"


def test_state_only_requests_skip_details_and_use_bigger_pages(fake_jellyfin):
    fake_jellyfin.items[("u-admin", "lib-movies")] = [movie_item(f"m{i}") for i in range(450)]
    with JellyfinClient(BASE_URL, API_KEY, page_size=200, state_page_size=1000) as client:
        items, _ = collect_movies(client.iter_movies("u-admin", "lib-movies", details=False))
    assert len(items) == 450
    [params] = fake_jellyfin.item_requests()
    assert "fields" not in params
    assert params["limit"] == "1000"
    assert params["enableUserData"] == "true"


def test_movies_by_id_batches_ids(fake_jellyfin):
    fake_jellyfin.items[("u-admin", "lib-movies")] = [movie_item(f"m{i}") for i in range(250)]
    with make_client() as client:
        found = client.movies_by_id("u-admin", "lib-movies", [f"m{i}" for i in range(250)])
    assert len(found) == 250
    requests = fake_jellyfin.item_requests()
    assert [len(p["ids"].split(",")) for p in requests] == [100, 100, 50]
    assert all("MediaSources" in p["fields"] for p in requests)
