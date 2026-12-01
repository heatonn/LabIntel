from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from typer.testing import CliRunner

from conftest import (
    API_KEY,
    BASE_URL,
    SONARR_KEY,
    SONARR_URL,
    load_fixture,
    seed_library,
    sonarr_file,
    sonarr_series,
)
from jft.cli import app
from jft.config import SonarrSettings
from jft.db.schema import SonarrRun, SonarrSeason, SonarrSeries
from jft.db.store import Store
from jft.http import ReadOnlyViolation
from jft.jellyfin.client import JellyfinClient
from jft.scan import fetch_snapshot
from jft.sonarr.client import SonarrAuthError, SonarrClient, SonarrError
from jft.sonarr.fetch import fetch_sonarr
from jft.sonarr.models import Series

runner = CliRunner()


def client() -> SonarrClient:
    return SonarrClient(SONARR_URL, SONARR_KEY)


# -- client ----------------------------------------------------------------------------


def test_sends_api_key_and_refuses_writes(fake_sonarr):
    with client() as c:
        c.system_status()
        assert fake_sonarr.router.calls.last.request.headers["X-Api-Key"] == SONARR_KEY
        with pytest.raises(ReadOnlyViolation):
            c.http.put("/api/v3/series/7", json={"id": 7})
        with pytest.raises(ReadOnlyViolation):
            c.http.post("/api/v3/tag", json={"label": "season-deletion"})


def test_series_fixture_parses():
    s = Series.model_validate(load_fixture("../sonarr/series.json"))
    assert s.tvdb_id == 300001 and s.ratings.votes == 8200 and s.ended
    assert [x.season_number for x in s.seasons] == [0, 1, 2]
    assert s.seasons[1].statistics.size_on_disk == 21_474_836_480


@pytest.mark.parametrize(("key", "exc"), [("status", SonarrAuthError), ("series", SonarrError)])
def test_errors(fake_sonarr, key, exc):
    fake_sonarr.failures[key] = 401 if exc is SonarrAuthError else 503
    with client() as c, pytest.raises(exc):
        if key == "status":
            c.system_status()
        else:
            c.series()


# -- fetch -------------------------------------------------------------------------------


def test_fetch_reduces_files_to_seasons(fake_sonarr):
    fake_sonarr.series = [sonarr_series(7, 1, seasons={1: 10, 2: 10, 3: 0}, tags=[1])]
    fake_sonarr.files[7] = [
        sonarr_file(1, 7, 1, 1, dateAdded="2025-04-21T03:00:00Z"),
        sonarr_file(2, 7, 1, 2, dateAdded="2025-04-22T03:00:00Z"),
        sonarr_file(3, 7, 2, 1, dateAdded="2026-01-05T00:00:00Z"),
    ]
    snap = fetch_sonarr(client())
    assert snap.status == "ok" and snap.complete and snap.version == "4.0.15.2941"
    [series] = snap.series
    assert series.tags == ["keep"] and series.votes == 8200 and series.last_season_number == 3
    by_num = {s.season_number: s for s in snap.seasons}
    assert set(by_num) == {0, 1, 2, 3}
    assert by_num[1].earliest_file_added_at == datetime(2025, 4, 21, 3, tzinfo=UTC)
    assert by_num[1].latest_file_added_at == datetime(2025, 4, 22, 3, tzinfo=UTC)
    assert by_num[2].earliest_file_added_at == datetime(2026, 1, 5, tzinfo=UTC)
    assert by_num[3].earliest_file_added_at is None and by_num[3].episode_file_count == 0
    assert by_num[1].previous_airing == datetime(2015, 10, 1, tzinfo=UTC)
    assert by_num[0].monitored is False  # specials


def test_series_without_files_skip_the_file_call(fake_sonarr):
    fake_sonarr.series = [sonarr_series(7, 1, seasons={1: 0})]
    fetch_sonarr(client())
    assert fake_sonarr.files_route.call_count == 0


def test_failed_file_call_marks_seasons_unobserved(fake_sonarr):
    fake_sonarr.series = [sonarr_series(7, 1), sonarr_series(8, 2)]
    fake_sonarr.failures["files:8"] = 500
    lines = []
    snap = fetch_sonarr(client(), progress=lines.append)
    assert snap.status == "ok" and not snap.complete
    observed = {s.sonarr_series_id: s.files_observed for s in snap.seasons}
    assert observed == {7: True, 8: False}
    assert any("Show s2" in w for w in snap.warnings)
    assert "1 series' files failed" in lines[-1]


def test_series_failure_is_a_failed_snapshot(fake_sonarr):
    fake_sonarr.failures["series"] = 500
    snap = fetch_sonarr(client())
    assert snap.status == "failed" and "500" in snap.error and snap.series == []


# -- settings ----------------------------------------------------------------------------


def test_settings(monkeypatch, jellyfin_env):
    assert SonarrSettings().configured() is False
    monkeypatch.setenv("SONARR_URL", SONARR_URL)
    with pytest.raises(ValueError, match="SONARR_API_KEY"):
        SonarrSettings().configured()
    monkeypatch.setenv("SONARR_API_KEY", SONARR_KEY)
    assert SonarrSettings().configured() is True


# -- store -------------------------------------------------------------------------------


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "test.db")


def save(store, fake_sonarr):
    scan_id = store.start_scan()
    return store.save_sonarr(fetch_sonarr(client()), scan_id), scan_id


def test_save_and_idempotence(store, fake_sonarr):
    fake_sonarr.series = [sonarr_series(7, 1), sonarr_series(8, 2, seasons={1: 5})]
    fake_sonarr.files[7] = [sonarr_file(1, 7, 1, 1)]
    first, _ = save(store, fake_sonarr)
    assert (first.series_new, first.series_updated, first.seasons_written) == (2, 0, 5)
    before = store.counts()
    second, _ = save(store, fake_sonarr)
    assert (second.series_new, second.series_updated) == (0, 2)
    after = store.counts()
    for table in ("sonarr_series", "sonarr_seasons"):
        assert before[table] == after[table]
    assert after["sonarr_runs"] == 2


def test_missing_series_and_seasons_are_marked(store, fake_sonarr):
    fake_sonarr.series = [sonarr_series(7, 1, seasons={1: 10, 2: 10}), sonarr_series(8, 2)]
    save(store, fake_sonarr)
    fake_sonarr.series = [sonarr_series(7, 1, seasons={1: 10})]  # s2 gone, show 8 gone
    save(store, fake_sonarr)
    with store.session() as s:
        gone = s.scalar(select(SonarrSeries).where(SonarrSeries.sonarr_id == 8))
        kept = s.scalar(select(SonarrSeries).where(SonarrSeries.sonarr_id == 7))
        seasons = {x.season_number: x.missing_since for x in kept.seasons}
    assert gone.missing_since is not None
    assert seasons[1] is None and seasons[2] is not None
    assert store.counts()["sonarr_series"] == 2  # never deleted


def test_unobserved_files_keep_previous_dates(store, fake_sonarr):
    fake_sonarr.series = [sonarr_series(7, 1)]
    fake_sonarr.files[7] = [sonarr_file(1, 7, 1, 1, dateAdded="2025-04-21T03:00:00Z")]
    save(store, fake_sonarr)
    fake_sonarr.failures["files:7"] = 500
    save(store, fake_sonarr)
    with store.session() as s:
        season = s.scalar(select(SonarrSeason).where(SonarrSeason.season_number == 1))
    assert season.earliest_file_added_at == datetime(2025, 4, 21, 3, tzinfo=UTC)
    assert season.files_observed is False


def test_failed_fetch_records_a_run_and_changes_nothing(store, fake_sonarr):
    fake_sonarr.series = [sonarr_series(7, 1)]
    save(store, fake_sonarr)
    fake_sonarr.failures["series"] = 500
    result, scan_id = save(store, fake_sonarr)
    assert result.series_updated == 0
    with store.session() as s:
        run = s.scalar(select(SonarrRun).where(SonarrRun.scan_id == scan_id))
    assert run.status == "failed" and "500" in run.error
    assert store.counts()["sonarr_series"] == 1


# -- commands ------------------------------------------------------------------------------


def test_check_and_scan_report_sonarr(fake_jellyfin, fake_sonarr, sonarr_env, tmp_path):
    seed_library(fake_jellyfin)
    fake_sonarr.series = [sonarr_series(7, 1), sonarr_series(8, 2, seasons={1: 3})]
    check = runner.invoke(app, ["check"])
    assert "Sonarr:    Sonarr 4.0.15.2941 - ok" in check.output
    db = tmp_path / "test.db"
    result = runner.invoke(app, ["scan", "--db", str(db)])
    assert result.exit_code == 0, result.output
    assert "Sonarr:    2 new series, 0 updated, 5 seasons written" in result.output
    dry = runner.invoke(app, ["scan", "--dry-run", "--db", str(db)])
    assert "Sonarr:    2 series, 5 seasons fetched (dry run, not saved)" in dry.output
    skipped = runner.invoke(app, ["scan", "--dry-run", "--skip-sonarr", "--db", str(db)])
    assert "Sonarr:" not in skipped.output


def test_check_without_sonarr_says_so(fake_jellyfin, jellyfin_env):
    assert "Sonarr:    not configured" in runner.invoke(app, ["check"]).output


def test_jellyfin_side_is_untouched_by_sonarr(fake_jellyfin, fake_sonarr, sonarr_env, tmp_path):
    seed_library(fake_jellyfin)
    db = tmp_path / "test.db"
    assert runner.invoke(app, ["scan", "--db", str(db)]).exit_code == 0
    with Store(db).session() as s, JellyfinClient(BASE_URL, API_KEY) as c:
        assert len(fetch_snapshot(c).movies) == 3
        assert s.scalar(select(SonarrRun)).status == "ok"
