"""A fake Jellyfin server built on respx, fed by the JSON files in tests/fixtures/jellyfin."""

import copy
import json
from pathlib import Path

import httpx
import pytest
import respx

FIXTURES = Path(__file__).parent / "fixtures" / "jellyfin"
BASE_URL = "http://jellyfin.test:8096"
API_KEY = "not-a-real-key"


def load_fixture(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def movie_item(item_id: str, name: str | None = None, **user_data) -> dict:
    """A movie item shaped like movie_item.json, with an ID, title and UserData overrides."""
    item = copy.deepcopy(load_fixture("movie_item.json"))
    item["Id"] = item_id
    item["Name"] = name or f"Movie {item_id}"
    item["MediaSources"][0]["Id"] = f"src-{item_id}"
    item["UserData"] = {
        "PlaybackPositionTicks": 0,
        "PlayCount": 0,
        "IsFavorite": False,
        "Played": False,
        "Key": item_id,
        "ItemId": item_id,
        **user_data,
    }
    return item


class FakeJellyfin:
    def __init__(self, router: respx.MockRouter):
        self.router = router
        self.system_info = load_fixture("system_info.json")
        self.users = load_fixture("users.json")
        self.virtual_folders = load_fixture("virtual_folders.json")
        # path -> HTTP status to return instead of the fixture, e.g. {"/Users": 500}
        self.failures: dict[str, int] = {}
        # (user_id, library_id) -> list of item dicts
        self.items: dict[tuple[str, str], list[dict]] = {}
        # (user_id, library_id) -> HTTP status to return instead of items
        self.item_failures: dict[tuple[str, str], int] = {}
        # (user_id, library_id) -> TotalRecordCount override
        self.reported_totals: dict[tuple[str, str], int] = {}

        router.get("/System/Info").mock(side_effect=lambda r: self._static(r, self.system_info))
        router.get("/Users").mock(side_effect=lambda r: self._static(r, self.users))
        router.get("/Library/VirtualFolders").mock(
            side_effect=lambda r: self._static(r, self.virtual_folders)
        )
        self.items_route = router.get("/Items").mock(side_effect=self._items)

    @staticmethod
    def _json(data) -> httpx.Response:
        return httpx.Response(200, json=data)

    def item_requests(self) -> list[httpx.QueryParams]:
        """Query parameters of every /Items request made so far."""
        return [call.request.url.params for call in self.items_route.calls]

    def _static(self, request: httpx.Request, data) -> httpx.Response:
        status = self.failures.get(request.url.path)
        return httpx.Response(status) if status else self._json(data)

    def _items(self, request: httpx.Request) -> httpx.Response:
        params = request.url.params
        key = (params["userId"], params["parentId"])
        if key in self.item_failures:
            return httpx.Response(self.item_failures[key])
        items = self.items.get(key, [])
        if "ids" in params:
            wanted = set(params["ids"].split(","))
            found = [i for i in items if i["Id"] in wanted]
            return self._json({"Items": found, "TotalRecordCount": len(found), "StartIndex": 0})
        start = int(params.get("startIndex", 0))
        limit = int(params.get("limit", len(items) or 1))
        return self._json(
            {
                "Items": items[start : start + limit],
                "TotalRecordCount": self.reported_totals.get(key, len(items)),
                "StartIndex": start,
            }
        )


@pytest.fixture
def fake_jellyfin():
    with respx.mock(base_url=BASE_URL, assert_all_called=False) as router:
        yield FakeJellyfin(router)


@pytest.fixture
def jellyfin_env(monkeypatch, tmp_path):
    """Point Settings at the fake server and keep any real .env out of the test.

    Also drops a minimal policy.yaml into the temp directory so commands that load the
    default policy path work without the repo's file.
    """
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("JELLYFIN_URL", BASE_URL)
    monkeypatch.setenv("JELLYFIN_API_KEY", API_KEY)
    (tmp_path / "policy.yaml").write_text("policy_version: 1\n", encoding="utf-8")


ADMIN_MOVIES = ("u-admin", "lib-movies")
FAMILY_MOVIES = ("u-family", "lib-movies")
ADMIN_4K = ("u-admin", "lib-4k")


def seed_library(fake: FakeJellyfin) -> FakeJellyfin:
    """m1 watched by admin, m2 never played, m3 in the 4K library (admin only)."""
    fake.items[ADMIN_MOVIES] = [
        movie_item("m1", Played=True, PlayCount=1, LastPlayedDate="2025-11-02T20:14:07.1234567Z"),
        movie_item("m2"),
    ]
    fake.items[FAMILY_MOVIES] = [
        movie_item("m1", IsFavorite=True),
        movie_item("m2", PlaybackPositionTicks=12_000_000_000),
    ]
    fake.items[ADMIN_4K] = [movie_item("m3")]
    return fake
