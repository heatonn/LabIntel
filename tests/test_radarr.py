import pytest
from sqlalchemy import select

from conftest import (
    ADMIN_MOVIES,
    API_KEY,
    BASE_URL,
    RADARR_KEYS,
    RADARR_URLS,
    load_fixture,
    movie_item,
    radarr_movie,
    seed_library,
)
from jft.config import RadarrSettings
from jft.db.schema import Movie, RadarrMovie, RadarrRun
from jft.db.store import Store
from jft.http import ReadOnlyViolation
from jft.jellyfin.client import JellyfinClient
from jft.radarr.client import RadarrAuthError, RadarrClient, RadarrError
from jft.radarr.fetch import fetch_radarr
from jft.radarr.models import Movie as RadarrMovieModel
from jft.scan import fetch_snapshot


def client(name="hd") -> RadarrClient:
    return RadarrClient(name, RADARR_URLS[name], RADARR_KEYS[name])


def clients() -> list[RadarrClient]:
    return [client("hd"), client("4k")]


# -- client --------------------------------------------------------------------------


def test_sends_api_key_header(fake_radarr):
    with client() as c:
        c.system_status()
    request = fake_radarr.router.calls.last.request
    assert request.headers["X-Api-Key"] == RADARR_KEYS["hd"]


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE"])
def test_non_get_is_refused_before_sending(fake_radarr, method):
    with client() as c, pytest.raises(ReadOnlyViolation):
        c.http.request(method, "/api/v3/movie")
    assert fake_radarr.router.calls.call_count == 0


def test_movie_fixture_parses():
    m = RadarrMovieModel.model_validate(load_fixture("../radarr/movie.json"))
    assert m.tmdb_id == 1001 and m.imdb_id == "tt0000001"
    assert m.movie_file.date_added == "2024-03-11T02:05:17Z"
    assert m.movie_file.quality.quality.resolution == 1080


def test_rejected_key_raises_auth_error(fake_radarr):
    fake_radarr.failures["hd"] = 401
    with client() as c, pytest.raises(RadarrAuthError):
        c.system_status()


def test_server_error_raises(fake_radarr):
    fake_radarr.failures["4k"] = 503
    with client("4k") as c, pytest.raises(RadarrError) as exc:
        c.movies()
    assert exc.value.status_code == 503


# -- fetch -----------------------------------------------------------------------------


def test_fetch_both_instances(fake_radarr):
    fake_radarr.movies["hd"] = [radarr_movie(1, 1), radarr_movie(2, 2)]
    fake_radarr.movies["4k"] = [radarr_movie(7, 1, movieFile=None, hasFile=False)]
    snap = fetch_radarr(clients())
    assert snap.complete
    assert [(i.name, i.status, i.movie_count) for i in snap.instances] == [
        ("hd", "ok", 2),
        ("4k", "ok", 1),
    ]
    hd1 = next(m for m in snap.movies if m.instance == "hd" and m.radarr_id == 1)
    assert hd1.file_added_at.isoformat() == "2024-03-11T02:05:17+00:00"
    assert hd1.resolution == 1080
    uhd = next(m for m in snap.movies if m.instance == "4k")
    assert uhd.file_added_at is None and not uhd.has_file


def test_failed_instance_does_not_stop_the_other(fake_radarr):
    fake_radarr.movies["hd"] = [radarr_movie(1, 1)]
    fake_radarr.failures["4k"] = 500
    lines = []
    snap = fetch_radarr(clients(), progress=lines.append)
    assert not snap.complete
    assert [i.status for i in snap.instances] == ["ok", "failed"]
    assert [m.instance for m in snap.movies] == ["hd"]
    assert any(line.startswith("Radarr 4k: FAILED") for line in lines)


# -- settings ------------------------------------------------------------------------


def test_instances_from_environment(radarr_env):
    names = [i.name for i in RadarrSettings().instances()]
    assert names == ["hd", "4k"]


def test_url_without_key_is_an_error(monkeypatch, jellyfin_env):
    monkeypatch.setenv("RADARR_HD_URL", RADARR_URLS["hd"])
    with pytest.raises(ValueError, match="RADARR_HD_API_KEY"):
        RadarrSettings().instances()


def test_no_instances_when_unset(jellyfin_env):
    assert RadarrSettings().instances() == []


# -- store -----------------------------------------------------------------------------


@pytest.fixture
def saved_library(fake_jellyfin, tmp_path):
    """A store with one Jellyfin scan saved (m1, m2, m3)."""
    seed_library(fake_jellyfin)
    store = Store(tmp_path / "test.db")
    scan_id = store.start_scan()
    with JellyfinClient(BASE_URL, API_KEY) as c:
        store.save_snapshot(fetch_snapshot(c), scan_id)
    return store, scan_id


def radarr_rows(store):
    with store.session() as s:
        rows = s.scalars(select(RadarrMovie)).all()
        return {
            (r.instance, r.radarr_id): (r.movie_id, r.matched_by, r.missing_since) for r in rows
        }


def test_matches_by_tmdb_then_imdb_and_records_unmatched(saved_library, fake_radarr):
    store, scan_id = saved_library
    fake_radarr.movies["hd"] = [
        radarr_movie(1, 1),  # tmdb 1001 -> m1
        radarr_movie(2, 2, tmdbId=999999),  # tmdb miss, imdb tt0000002 -> m2
        radarr_movie(3, 42),  # nothing in Jellyfin
    ]
    fake_radarr.movies["4k"] = [radarr_movie(9, 1)]  # the 4K copy of m1
    result = store.save_radarr(fetch_radarr(clients()), scan_id)
    assert (result.movies_written, result.matched, result.unmatched) == (4, 3, 1)

    with store.session() as s:
        ids = {m.jellyfin_item_id: m.id for m in s.scalars(select(Movie)).all()}
    rows = radarr_rows(store)
    assert rows[("hd", 1)] == (ids["m1"], "tmdb", None)
    assert rows[("hd", 2)] == (ids["m2"], "imdb", None)
    assert rows[("hd", 3)] == (None, None, None)
    assert rows[("4k", 9)] == (ids["m1"], "tmdb", None)


def test_save_radarr_is_idempotent(saved_library, fake_radarr):
    store, scan_id = saved_library
    fake_radarr.movies["hd"] = [radarr_movie(1, 1)]
    store.save_radarr(fetch_radarr(clients()), scan_id)
    before = store.counts()
    store.save_radarr(fetch_radarr(clients()), store.start_scan())
    after = store.counts()
    for table in ("radarr_movies", "movies"):
        assert before[table] == after[table]
    assert after["radarr_runs"] == before["radarr_runs"] + 2


def test_failed_instance_leaves_its_rows_alone(saved_library, fake_radarr):
    store, scan_id = saved_library
    fake_radarr.movies["hd"] = [radarr_movie(1, 1)]
    fake_radarr.movies["4k"] = [radarr_movie(9, 1)]
    store.save_radarr(fetch_radarr(clients()), scan_id)

    fake_radarr.failures["4k"] = 500
    fake_radarr.movies["hd"] = []  # hd answered and now lists nothing
    scan2 = store.start_scan()
    store.save_radarr(fetch_radarr(clients()), scan2)

    rows = radarr_rows(store)
    assert rows[("hd", 1)][2] is not None  # hd answered: marked missing
    assert rows[("4k", 9)][2] is None  # 4k failed: untouched
    with store.session() as s:
        runs = {
            (r.instance): r.status
            for r in s.scalars(select(RadarrRun).where(RadarrRun.scan_id == scan2)).all()
        }
    assert runs == {"hd": "ok", "4k": "failed"}


def test_radarr_links_to_movies_from_earlier_scans(saved_library, fake_radarr, fake_jellyfin):
    """A movie Jellyfin reported last time but not this time still matches."""
    store, _ = saved_library
    fake_jellyfin.items[ADMIN_MOVIES] = [movie_item("m1")]  # m2 gone from this scan
    scan2 = store.start_scan()
    with JellyfinClient(BASE_URL, API_KEY) as c:
        store.save_snapshot(fetch_snapshot(c), scan2)
    fake_radarr.movies["hd"] = [radarr_movie(2, 2)]
    result = store.save_radarr(fetch_radarr(clients()), scan2)
    assert result.matched == 1


def test_filename_fallback_links_misidentified_titles(saved_library, fake_radarr):
    """Jellyfin and Radarr disagree on IDs but point at the same file."""
    store, scan_id = saved_library
    # Radarr thinks this file is movie 77; Jellyfin calls the same file m1.
    fake_radarr.movies["hd"] = [
        radarr_movie(
            1, 77, movieFile={**radarr_movie(1, 77)["movieFile"], "path": "/data/x/Movie m1.mkv"}
        )
    ]
    result = store.save_radarr(fetch_radarr(clients()), scan_id)
    assert result.matched == 1
    with store.session() as s:
        row = s.scalar(select(RadarrMovie).where(RadarrMovie.radarr_id == 1))
        m1 = s.scalar(select(Movie).where(Movie.jellyfin_item_id == "m1"))
    assert row.movie_id == m1.id and row.matched_by == "filename"


def test_filename_fallback_ignores_case_and_separators(saved_library, fake_radarr):
    store, scan_id = saved_library
    fake_radarr.movies["hd"] = [
        radarr_movie(
            1,
            77,
            movieFile={**radarr_movie(1, 77)["movieFile"], "path": "D:\\Movies\\MOVIE M1.MKV"},
        )
    ]
    assert store.save_radarr(fetch_radarr(clients()), scan_id).matched == 1


def test_ids_win_over_filename(saved_library, fake_radarr):
    """A correct ID match is kept even when the file name points elsewhere."""
    store, scan_id = saved_library
    fake_radarr.movies["hd"] = [
        radarr_movie(
            1, 2, movieFile={**radarr_movie(1, 2)["movieFile"], "path": "/data/x/Movie m1.mkv"}
        )
    ]
    store.save_radarr(fetch_radarr(clients()), scan_id)
    with store.session() as s:
        row = s.scalar(select(RadarrMovie).where(RadarrMovie.radarr_id == 1))
        m2 = s.scalar(select(Movie).where(Movie.jellyfin_item_id == "m2"))
    assert row.movie_id == m2.id and row.matched_by == "tmdb"


def test_tags_popularity_and_ratings_are_fetched(fake_radarr):
    fake_radarr.movies["hd"] = [radarr_movie(1, 1, tags=[1, 3]), radarr_movie(2, 2, tags=[99])]
    snap = fetch_radarr([client("hd")])
    one, two = snap.movies
    assert one.tags == ["keep", "transcode"]
    assert two.tags == []  # unknown tag id is dropped, not an error
    assert one.popularity == 12.345 and one.tmdb_votes == 3120 and one.tmdb_rating == 7.1
    assert one.imdb_votes == 48213 and one.imdb_rating == 7.4


def test_tags_and_popularity_are_saved_and_loaded(saved_library, fake_radarr):
    from datetime import UTC, datetime

    from jft.config import Policy
    from jft.facts import load_facts

    store, scan_id = saved_library
    fake_radarr.movies["hd"] = [radarr_movie(1, 1, tags=[1], popularity=80.5)]
    store.save_radarr(fetch_radarr(clients()), scan_id)
    _, facts = load_facts(store, Policy(policy_version=1), datetime.now(UTC))
    m1 = next(f for f in facts if f.jellyfin_item_id == "m1")
    assert m1.radarr[0].tags == ["keep"] and m1.radarr[0].popularity == 80.5
    assert m1.radarr[0].tmdb_votes == 3120
