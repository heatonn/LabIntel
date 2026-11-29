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


def _number(item_id: str) -> int:
    return int("".join(ch for ch in item_id if ch.isdigit()) or "0")


def movie_item(item_id: str, name: str | None = None, **user_data) -> dict:
    """A movie item shaped like movie_item.json, with an ID, title and UserData overrides.

    Provider IDs are derived from the item ID ("m1" -> Tmdb 1001, Imdb tt0000001) so Radarr
    fixtures can match them.
    """
    item = copy.deepcopy(load_fixture("movie_item.json"))
    item["Id"] = item_id
    item["Name"] = name or f"Movie {item_id}"
    item["MediaSources"][0]["Id"] = f"src-{item_id}"
    n = _number(item_id)
    item["ProviderIds"] = {"Imdb": f"tt{n:07d}", "Tmdb": str(1000 + n)}
    item["Path"] = item["MediaSources"][0]["Path"] = (
        f"/media/movies/Movie {item_id}/Movie {item_id}.mkv"
    )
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

        # user id -> HTTP status for that user's watchlist (filters=Likes) request
        self.watchlist_failures: dict[str, int] = {}
        # Collections (BoxSets): id -> {"Name", "Items": [item ids]}; writes are recorded.
        self.collections: dict[str, dict] = {}
        self.collection_writes: list[tuple[str, str, dict]] = []  # (method, path, params)

        router.get("/System/Info").mock(side_effect=lambda r: self._static(r, self.system_info))
        router.get("/Users").mock(side_effect=lambda r: self._static(r, self.users))
        router.get("/Library/VirtualFolders").mock(
            side_effect=lambda r: self._static(r, self.virtual_folders)
        )
        self.items_route = router.get("/Items").mock(side_effect=self._items)
        router.post("/Collections").mock(side_effect=self._create_collection)
        router.route(method="POST", path__regex=r"^/Collections/(?P<cid>[\w-]+)/Items$").mock(
            side_effect=self._collection_items_write
        )
        router.route(method="DELETE", path__regex=r"^/Collections/(?P<cid>[\w-]+)/Items$").mock(
            side_effect=self._collection_items_write
        )

    def _all_items(self) -> dict[str, dict]:
        found: dict[str, dict] = {}
        for items in self.items.values():
            for i in items:
                found.setdefault(i["Id"], i)
        return found

    def _create_collection(self, request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        self.collection_writes.append(("POST", "/Collections", params))
        cid = f"col-{len(self.collections) + 1}"
        ids = [i for i in params.get("ids", "").split(",") if i]
        self.collections[cid] = {"Name": params["name"], "Items": ids}
        return httpx.Response(200, json={"Id": cid})

    def _collection_items_write(self, request: httpx.Request, cid: str) -> httpx.Response:
        params = dict(request.url.params)
        self.collection_writes.append((request.method, request.url.path, params))
        if cid not in self.collections:
            return httpx.Response(404)
        ids = [i for i in params.get("ids", "").split(",") if i]
        members = self.collections[cid]["Items"]
        if request.method == "POST":
            members.extend(i for i in ids if i not in members)
        else:
            self.collections[cid]["Items"] = [i for i in members if i not in ids]
        return httpx.Response(204)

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
        if params.get("includeItemTypes") == "BoxSet":  # listing the collections
            found = [
                {"Id": cid, "Name": c["Name"], "Type": "BoxSet"}
                for cid, c in self.collections.items()
            ]
            return self._json({"Items": found, "TotalRecordCount": len(found), "StartIndex": 0})
        if params.get("parentId") in self.collections:  # a collection's members
            if "userId" not in params:  # the real server answers with nothing for no user
                return self._json({"Items": [], "TotalRecordCount": 0, "StartIndex": 0})
            library = self._all_items()
            found = [
                {
                    "Id": i,
                    "Name": library.get(i, {}).get("Name", i),
                    "Type": library.get(i, {}).get("Type", "Movie"),
                }
                for i in self.collections[params["parentId"]]["Items"]
            ]
            return self._json({"Items": found, "TotalRecordCount": len(found), "StartIndex": 0})
        if params.get("filters") == "Likes":  # a user's watchlist, across every library
            user = params["userId"]
            if user in self.watchlist_failures:
                return httpx.Response(self.watchlist_failures[user])
            types = set(params.get("includeItemTypes", "").split(","))
            found, seen = [], set()
            for (uid, _lib), items in self.items.items():
                for i in items:
                    liked = i.get("UserData", {}).get("Likes")
                    if uid == user and liked and i["Id"] not in seen:
                        if i.get("Type", "Movie") in types:
                            seen.add(i["Id"])
                            found.append(
                                {"Id": i["Id"], "Name": i["Name"], "Type": i.get("Type", "Movie")}
                            )
            return self._json({"Items": found, "TotalRecordCount": len(found), "StartIndex": 0})
        key = (params["userId"], params["parentId"])
        if key in self.item_failures:
            return httpx.Response(self.item_failures[key])
        wanted_type = params.get("includeItemTypes")
        items = [
            i
            for i in self.items.get(key, [])
            if not wanted_type or i.get("Type", "Movie") == wanted_type
        ]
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


@pytest.fixture(autouse=True)
def no_retry_sleep(monkeypatch):
    """Retries must not really wait in tests; the list records the waits asked for."""
    slept: list[float] = []
    monkeypatch.setattr("jft.http._sleep", slept.append)
    return slept


@pytest.fixture
def fake_jellyfin():
    with respx.mock(base_url=BASE_URL, assert_all_called=False) as router:
        yield FakeJellyfin(router)


RADARR_URLS = {"hd": "http://radarr-hd.test:7878", "4k": "http://radarr-4k.test:7878"}
RADARR_KEYS = {"hd": "hd-not-a-real-key", "4k": "4k-not-a-real-key"}


def radarr_movie(radarr_id: int, n: int, **overrides) -> dict:
    """A Radarr movie shaped like radarr/movie.json whose IDs match Jellyfin item f"m{n}"."""
    item = copy.deepcopy(load_fixture("../radarr/movie.json"))
    item["id"] = radarr_id
    item["title"] = f"Movie m{n}"
    item["tmdbId"] = 1000 + n
    item["imdbId"] = f"tt{n:07d}"
    item["movieFile"]["movieId"] = radarr_id
    # Same file name as the matching Jellyfin item, under Radarr's own mount.
    item["movieFile"]["path"] = f"/data/movies/Movie m{n}/Movie m{n}.mkv"
    item.update(overrides)
    return item


class FakeRadarr:
    """Two Radarr instances ("hd" and "4k") on one respx router."""

    def __init__(self, router: respx.MockRouter):
        self.router = router
        self.movies: dict[str, list[dict]] = {"hd": [], "4k": []}
        self.failures: dict[str, int] = {}  # instance -> HTTP status for every request
        # Tag id -> label per instance. Movies reference tags by id.
        self.tags: dict[str, dict[int, str]] = {
            "hd": {1: "keep", 2: "deletion", 3: "transcode"},
            "4k": {1: "keep", 2: "deletion", 3: "transcode"},
        }
        self.routes = {}
        self.writes: list[tuple[str, str, str, dict]] = []  # (instance, method, path, body)
        for name, url in RADARR_URLS.items():
            router.get(f"{url}/api/v3/system/status").mock(
                side_effect=lambda r, name=name: self._status(name)
            )
            router.get(f"{url}/api/v3/tag").mock(side_effect=lambda r, name=name: self._tags(name))
            router.post(f"{url}/api/v3/tag").mock(
                side_effect=lambda r, name=name: self._create_tag(name, r)
            )
            router.put(f"{url}/api/v3/movie/editor").mock(
                side_effect=lambda r, name=name: self._editor(name, r)
            )
            self.routes[name] = router.get(f"{url}/api/v3/movie").mock(
                side_effect=lambda r, name=name: self._movies(name)
            )

    def _status(self, name: str) -> httpx.Response:
        if name in self.failures:
            return httpx.Response(self.failures[name])
        return httpx.Response(
            200, json={"appName": "Radarr", "instanceName": f"Radarr {name}", "version": "5.14.0"}
        )

    def _tags(self, name: str) -> httpx.Response:
        if name in self.failures:
            return httpx.Response(self.failures[name])
        return httpx.Response(
            200, json=[{"id": i, "label": label} for i, label in self.tags[name].items()]
        )

    def _create_tag(self, name: str, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.writes.append((name, "POST", "/api/v3/tag", body))
        new_id = max(self.tags[name], default=0) + 1
        self.tags[name][new_id] = body["label"]
        return httpx.Response(201, json={"id": new_id, "label": body["label"]})

    def _editor(self, name: str, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.writes.append((name, "PUT", "/api/v3/movie/editor", body))
        wanted = set(body["movieIds"])
        for movie in self.movies[name]:
            if movie["id"] not in wanted:
                continue
            tags = set(movie.get("tags", []))
            if body["applyTags"] == "add":
                tags |= set(body["tags"])
            elif body["applyTags"] == "remove":
                tags -= set(body["tags"])
            movie["tags"] = sorted(tags)
        return httpx.Response(202, json=[m for m in self.movies[name] if m["id"] in wanted])

    def tag_labels(self, name: str, radarr_id: int) -> list[str]:
        movie = next(m for m in self.movies[name] if m["id"] == radarr_id)
        return sorted(self.tags[name][t] for t in movie.get("tags", []) if t in self.tags[name])

    def _movies(self, name: str) -> httpx.Response:
        if name in self.failures:
            return httpx.Response(self.failures[name])
        return httpx.Response(200, json=self.movies[name])


@pytest.fixture
def fake_radarr(fake_jellyfin):
    return FakeRadarr(fake_jellyfin.router)


SONARR_URL = "http://sonarr.test:8989"
SONARR_KEY = "sonarr-not-a-real-key"


def sonarr_series(
    sonarr_id: int, n: int, seasons: dict[int, int] | None = None, **overrides
) -> dict:
    """A series shaped like sonarr/series.json. `seasons` maps season number -> file count
    (10 episodes each); default is seasons 1 and 2 with files."""
    item = copy.deepcopy(load_fixture("../sonarr/series.json"))
    item["id"] = sonarr_id
    item["title"] = f"Show s{n}"
    item["tvdbId"] = 300000 + n
    item["imdbId"] = f"tt{300000 + n:07d}"
    item["path"] = f"/data/tv/Show s{n}"
    if seasons is not None:
        item["seasons"] = [item["seasons"][0]] + [
            {
                "seasonNumber": num,
                "monitored": True,
                "statistics": {
                    "previousAiring": f"20{14 + num}-10-01T00:00:00Z",
                    "episodeFileCount": files,
                    "episodeCount": 10,
                    "totalEpisodeCount": 10,
                    "sizeOnDisk": files * 2_000_000_000,
                    "percentOfEpisodes": 100.0 * files / 10,
                },
            }
            for num, files in sorted(seasons.items())
        ]
    item.update(overrides)
    return item


def sonarr_file(file_id: int, series_id: int, season: int, episode: int, **overrides) -> dict:
    item = copy.deepcopy(load_fixture("../sonarr/episodefile.json"))
    item["id"] = file_id
    item["seriesId"] = series_id
    item["seasonNumber"] = season
    item["path"] = f"/data/tv/series{series_id}/Season {season:02d}/S{season:02d}E{episode:02d}.mkv"
    item.update(overrides)
    return item


class FakeSonarr:
    def __init__(self, router: respx.MockRouter):
        self.router = router
        self.series: list[dict] = []
        self.files: dict[int, list[dict]] = {}  # series id -> episode files
        self.tags: dict[int, str] = {1: "keep", 2: "transcoded"}
        self.failures: dict[str, int] = {}  # "status" / "series" / "tag" / "files:<id>" / "put"
        self.writes: list[tuple[str, str, dict]] = []  # (method, path, body)
        router.get(f"{SONARR_URL}/api/v3/system/status").mock(side_effect=self._status)
        router.get(f"{SONARR_URL}/api/v3/tag").mock(side_effect=self._tags)
        router.post(f"{SONARR_URL}/api/v3/tag").mock(side_effect=self._create_tag)
        router.get(f"{SONARR_URL}/api/v3/series").mock(side_effect=self._series)
        sonarr = httpx.URL(SONARR_URL)  # explicit host/port: the router's base_url is Jellyfin's
        router.route(
            method="PUT",
            scheme=sonarr.scheme,
            host=sonarr.host,
            port=sonarr.port,
            path__regex=r"^/api/v3/series/(?P<sid>\d+)$",
        ).mock(side_effect=self._put_series)
        self.files_route = router.get(f"{SONARR_URL}/api/v3/episodefile").mock(
            side_effect=self._files
        )

    def _create_tag(self, request) -> httpx.Response:
        body = json.loads(request.content)
        self.writes.append(("POST", "/api/v3/tag", body))
        new_id = max(self.tags, default=0) + 1
        self.tags[new_id] = body["label"]
        return httpx.Response(201, json={"id": new_id, "label": body["label"]})

    def _put_series(self, request, sid: str) -> httpx.Response:
        body = json.loads(request.content)
        self.writes.append(("PUT", f"/api/v3/series/{sid}", body))
        if "put" in self.failures:
            return httpx.Response(self.failures["put"])
        for i, s in enumerate(self.series):
            if s["id"] == int(sid):
                self.series[i] = body
                return httpx.Response(202, json=body)
        return httpx.Response(404)

    def season_monitored(self, sid: int, number: int) -> bool:
        s = next(x for x in self.series if x["id"] == sid)
        return next(x["monitored"] for x in s["seasons"] if x["seasonNumber"] == number)

    def tag_labels(self, sid: int) -> list[str]:
        s = next(x for x in self.series if x["id"] == sid)
        return sorted(self.tags[t] for t in s.get("tags", []) if t in self.tags)

    def _status(self, request) -> httpx.Response:
        if "status" in self.failures:
            return httpx.Response(self.failures["status"])
        return httpx.Response(200, json={"appName": "Sonarr", "version": "4.0.15.2941"})

    def _tags(self, request) -> httpx.Response:
        if "tag" in self.failures:
            return httpx.Response(self.failures["tag"])
        return httpx.Response(
            200, json=[{"id": i, "label": label} for i, label in self.tags.items()]
        )

    def _series(self, request) -> httpx.Response:
        if "series" in self.failures:
            return httpx.Response(self.failures["series"])
        return httpx.Response(200, json=self.series)

    def _files(self, request) -> httpx.Response:
        series_id = int(request.url.params["seriesId"])
        if f"files:{series_id}" in self.failures:
            return httpx.Response(self.failures[f"files:{series_id}"])
        return httpx.Response(200, json=self.files.get(series_id, []))


@pytest.fixture
def fake_sonarr(fake_jellyfin):
    return FakeSonarr(fake_jellyfin.router)


@pytest.fixture
def sonarr_env(monkeypatch, jellyfin_env):
    monkeypatch.setenv("SONARR_URL", SONARR_URL)
    monkeypatch.setenv("SONARR_API_KEY", SONARR_KEY)


@pytest.fixture
def radarr_env(monkeypatch, jellyfin_env):
    for name, url in RADARR_URLS.items():
        monkeypatch.setenv(f"RADARR_{name.upper()}_URL", url)
        monkeypatch.setenv(f"RADARR_{name.upper()}_API_KEY", RADARR_KEYS[name])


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


def _user_data(item_id: str, **overrides) -> dict:
    return {
        "PlaybackPositionTicks": 0,
        "PlayCount": 0,
        "IsFavorite": False,
        "Played": False,
        "Key": item_id,
        "ItemId": item_id,
        **overrides,
    }


def series_item(series_id: str, n: int, **user_data) -> dict:
    """A Jellyfin Series item. Provider IDs line up with sonarr_series(_, n)."""
    return {
        "Id": series_id,
        "Name": f"Show s{n}",
        "Type": "Series",
        "ProductionYear": 2015,
        "DateCreated": "2025-04-20T10:00:00.0000000Z",
        "Path": f"/media/tv/Show s{n}",
        "ProviderIds": {"Tvdb": str(300000 + n), "Imdb": f"tt{300000 + n:07d}"},
        "ChildCount": 2,
        "UserData": _user_data(series_id, PlayedPercentage=0.0, UnplayedItemCount=20, **user_data),
    }


def season_item(season_id: str, series_id: str, number: int) -> dict:
    return {
        "Id": season_id,
        "Name": f"Season {number}",
        "Type": "Season",
        "IndexNumber": number,
        "SeriesId": series_id,
        "UserData": _user_data(season_id, PlayedPercentage=0.0, UnplayedItemCount=10),
    }


def episode_item(
    episode_id: str, series_id: str, season_id: str, season: int, number: int, **user_data
) -> dict:
    return {
        "Id": episode_id,
        "Name": f"Episode {number}",
        "Type": "Episode",
        "IndexNumber": number,
        "ParentIndexNumber": season,
        "SeriesId": series_id,
        "SeasonId": season_id,
        "PremiereDate": f"20{14 + season}-10-{number:02d}T00:00:00.0000000Z",
        "DateCreated": "2025-04-21T03:00:00.0000000Z",
        "UserData": _user_data(episode_id, **user_data),
    }


def seed_show(
    fake: "FakeJellyfin",
    user_ids=("u-admin", "u-family"),
    lib="lib-tv",
    n=1,
    seasons=(1, 2),
    episodes=3,
) -> dict[str, list[dict]]:
    """Put one show with `seasons` x `episodes` into the TV library for the given users.
    Returns the episode dicts keyed by episode id so tests can tweak UserData."""
    sid = f"s{n}"
    items: list[dict] = [series_item(sid, n)]
    eps: dict[str, list[dict]] = {}
    for season in seasons:
        season_id = f"{sid}-s{season}"
        items.append(season_item(season_id, sid, season))
        for e in range(1, episodes + 1):
            ep = episode_item(f"{sid}-s{season}e{e}", sid, season_id, season, e)
            items.append(ep)
            eps.setdefault(season_id, []).append(ep)
    for uid in user_ids:
        fake.items.setdefault((uid, lib), []).extend(copy.deepcopy(items))
    return eps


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
