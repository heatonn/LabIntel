import json
import re
from pathlib import Path

from typer.testing import CliRunner

from conftest import movie_item, radarr_movie
from jft import __version__
from jft.cli import app

REPO_ROOT = Path(__file__).resolve().parents[1]
runner = CliRunner()


def test_version():
    result = runner.invoke(app, ["version"])
    assert result.exit_code == 0
    assert __version__ in result.output


def test_config_redacts_api_key(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("JELLYFIN_URL", "http://jellyfin.test:8096")
    monkeypatch.setenv("JELLYFIN_API_KEY", "not-a-real-key")

    result = runner.invoke(app, ["config", "--policy", str(REPO_ROOT / "policy.yaml")])

    assert result.exit_code == 0, result.output
    assert "configured" in result.output
    assert "not-a-real-key" not in result.output


def test_config_reports_missing_secrets(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("JELLYFIN_URL", raising=False)
    monkeypatch.delenv("JELLYFIN_API_KEY", raising=False)

    result = runner.invoke(app, ["config", "--policy", str(REPO_ROOT / "policy.yaml")])

    assert result.exit_code == 0, result.output
    assert "Jellyfin API key: missing" in result.output


def test_check_lists_server_and_library_visibility(fake_jellyfin, jellyfin_env):
    result = runner.invoke(app, ["check"])
    assert result.exit_code == 0, result.output
    assert "Jellyfin 10.11.0" in result.output
    assert "Movies [movies] - visible to 2/3 users" in result.output
    assert "Movies 4K [movies] - visible to 1/3 users" in result.output
    assert "Shows [tvshows] - not scanned" in result.output
    assert "Home Videos [mixed] - not scanned" in result.output


def test_check_reports_rejected_key(fake_jellyfin, jellyfin_env):
    fake_jellyfin.failures["/System/Info"] = 401
    result = runner.invoke(app, ["check"])
    assert result.exit_code == 1
    assert "Connection failed" in result.output


def test_commands_need_connection_settings(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "policy.yaml").write_text("policy_version: 1\n", encoding="utf-8")
    monkeypatch.delenv("JELLYFIN_URL", raising=False)
    monkeypatch.delenv("JELLYFIN_API_KEY", raising=False)
    result = runner.invoke(app, ["check"])
    assert result.exit_code == 2
    assert "JELLYFIN_URL" in result.output


def test_missing_policy_file_is_a_usage_error(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["check", "--policy", "nope.yaml"])
    assert result.exit_code == 2
    assert "Policy file not found: nope.yaml" in result.output


def test_scan_dry_run_json(fake_jellyfin, jellyfin_env):
    fake_jellyfin.items[("u-admin", "lib-movies")] = [movie_item("m1")]
    result = runner.invoke(app, ["scan", "--dry-run", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)  # progress lines go to stderr
    assert [m["jellyfin_item_id"] for m in data["movies"]] == ["m1"]
    assert {c["status"] for c in data["coverage"]} == {"ok", "no_access"}


def test_scan_dry_run_output_file(fake_jellyfin, jellyfin_env, tmp_path):
    fake_jellyfin.items[("u-admin", "lib-movies")] = [movie_item("m1")]
    out = tmp_path / "snapshot.json"
    result = runner.invoke(app, ["scan", "--dry-run", "--output", str(out)])
    assert result.exit_code == 0, result.output
    assert json.loads(out.read_text(encoding="utf-8"))["server"]["version"] == "10.11.0"
    assert "Movies:    1 in 2 libraries" in result.output


def test_scan_summary_flags_incomplete_coverage(fake_jellyfin, jellyfin_env):
    fake_jellyfin.item_failures[("u-family", "lib-movies")] = 500
    result = runner.invoke(app, ["scan", "--dry-run"])
    assert result.exit_code == 0, result.output
    assert "(INCOMPLETE)" in result.output
    assert "failed: user u-family / library lib-movies" in result.output


def test_scan_saves_and_is_idempotent(fake_jellyfin, jellyfin_env, tmp_path):
    fake_jellyfin.items[("u-admin", "lib-movies")] = [movie_item("m1"), movie_item("m2")]
    db = tmp_path / "test.db"

    first = runner.invoke(app, ["scan", "--db", str(db)])
    assert first.exit_code == 0, first.output
    assert "Saved:     scan #1 complete: 2 new movies, 0 updated" in first.output
    assert db.exists()

    second = runner.invoke(app, ["scan", "--db", str(db)])
    assert second.exit_code == 0, second.output
    assert "scan #2 complete: 0 new movies, 2 updated" in second.output


def test_scan_records_failure_when_server_is_down(fake_jellyfin, jellyfin_env, tmp_path):
    fake_jellyfin.failures["/Users"] = 500
    db = tmp_path / "test.db"
    result = runner.invoke(app, ["scan", "--db", str(db)])
    assert result.exit_code == 1
    assert "Scan failed" in result.output
    from jft.db.store import Store

    assert Store(db).latest_scan().status == "failed"


def test_dry_run_writes_no_database(fake_jellyfin, jellyfin_env, tmp_path):
    fake_jellyfin.items[("u-admin", "lib-movies")] = [movie_item("m1")]
    db = tmp_path / "test.db"
    result = runner.invoke(app, ["scan", "--dry-run", "--db", str(db)])
    assert result.exit_code == 0, result.output
    assert not db.exists()


def test_check_shows_radarr_instances(fake_radarr, radarr_env):
    fake_radarr.failures["4k"] = 401
    result = runner.invoke(app, ["check"])
    assert result.exit_code == 0, result.output
    assert "Radarr hd: Radarr 5.14.0 - ok" in result.output
    assert "Radarr 4k: FAILED" in result.output


def test_check_without_radarr_says_so(fake_jellyfin, jellyfin_env):
    result = runner.invoke(app, ["check"])
    assert "Radarr:    not configured" in result.output


def test_scan_saves_radarr_and_reports_matches(fake_jellyfin, fake_radarr, radarr_env, tmp_path):
    fake_jellyfin.items[("u-admin", "lib-movies")] = [movie_item("m1"), movie_item("m2")]
    fake_radarr.movies["hd"] = [radarr_movie(1, 1), radarr_movie(3, 42)]
    fake_radarr.movies["4k"] = [radarr_movie(9, 1)]
    db = tmp_path / "test.db"
    result = runner.invoke(app, ["scan", "--db", str(db)])
    assert result.exit_code == 0, result.output
    assert "Radarr hd: 2 movies, 2 with a file" in result.output
    assert "Radarr:    3 movies saved, 2 matched to Jellyfin, 1 unmatched" in result.output


def test_scan_dry_run_fetches_radarr_but_saves_nothing(
    fake_jellyfin, fake_radarr, radarr_env, tmp_path
):
    fake_jellyfin.items[("u-admin", "lib-movies")] = [movie_item("m1")]
    fake_radarr.movies["hd"] = [radarr_movie(1, 1)]
    db = tmp_path / "test.db"
    result = runner.invoke(app, ["scan", "--dry-run", "--db", str(db)])
    assert result.exit_code == 0, result.output
    assert "Radarr:    1 movies fetched (dry run, not saved)" in result.output
    assert not db.exists()


def test_skip_radarr_flag(fake_jellyfin, fake_radarr, radarr_env, tmp_path):
    fake_jellyfin.items[("u-admin", "lib-movies")] = [movie_item("m1")]
    result = runner.invoke(app, ["scan", "--dry-run", "--skip-radarr"])
    assert result.exit_code == 0, result.output
    assert "Radarr" not in result.output
    assert fake_radarr.routes["hd"].call_count == 0


def test_report_needs_a_scan(jellyfin_env, tmp_path):
    missing = runner.invoke(app, ["report", "--db", str(tmp_path / "none.db")])
    assert missing.exit_code == 2 and "run `jft scan`" in missing.output
    from jft.db.store import Store

    Store(tmp_path / "empty.db")
    empty = runner.invoke(app, ["report", "--db", str(tmp_path / "empty.db")])
    assert empty.exit_code == 1 and "No completed scan" in empty.output


def test_report_summarises_and_lists(fake_jellyfin, jellyfin_env, tmp_path):
    from conftest import seed_library

    seed_library(fake_jellyfin)
    db = tmp_path / "test.db"
    assert runner.invoke(app, ["scan", "--db", str(db)]).exit_code == 0
    result = runner.invoke(app, ["report", "--db", str(db), "--show", "never_played"])
    assert result.exit_code == 0, result.output
    assert "Scan:      #1 (complete)" in result.output
    assert "Users:     3 in scope" in result.output
    # m1 favourited by family -> protected; m2 has a resume position -> protected;
    # m3 never played and first seen just now -> recently_added (protected).
    assert re.search(r"^protected\s+3\s", result.output, re.M)
    assert re.search(r"^never_played\s+0\s", result.output, re.M)
    assert "Why protected / doubted:" in result.output
    assert "never_played: 0 movies" in result.output


def _scanned(fake_jellyfin, tmp_path):
    from conftest import seed_library

    seed_library(fake_jellyfin)
    db = tmp_path / "test.db"
    assert runner.invoke(app, ["scan", "--db", str(db)]).exit_code == 0
    return db


def test_report_csv_export_scrubs_usernames_by_default(fake_jellyfin, jellyfin_env, tmp_path):
    db = _scanned(fake_jellyfin, tmp_path)
    out = tmp_path / "findings.csv"
    result = runner.invoke(app, ["report", "--db", str(db), "--format", "csv", "--out", str(out)])
    assert result.exit_code == 0, result.output
    text = out.read_text(encoding="utf-8")
    header = text.splitlines()[0]
    assert header.startswith("jellyfin_item_id,title,year,category,reasons,flags,explanation")
    assert "admin-user" not in text and "family-user" not in text
    assert text.count("\n") == 4  # header + 3 movies

    with_users = runner.invoke(
        app, ["report", "--db", str(db), "--format", "csv", "--include-users"]
    )
    assert "family-user" in with_users.stdout or "admin-user" in with_users.stdout


def test_report_json_export_to_stdout(fake_jellyfin, jellyfin_env, tmp_path):
    db = _scanned(fake_jellyfin, tmp_path)
    result = runner.invoke(app, ["report", "--db", str(db), "--format", "json"])
    assert result.exit_code == 0, result.output
    doc = json.loads(result.stdout)
    assert doc["scan_id"] == 1 and len(doc["findings"]) == 3
    assert "immediate pool reclaim: unknown" in doc["size_note"]
    assert {f["category"] for f in doc["findings"]} == {"protected"}


def test_keep_snooze_unkeep_change_the_report(fake_jellyfin, jellyfin_env, tmp_path):
    from conftest import ADMIN_MOVIES, FAMILY_MOVIES
    from jft.db.store import Store

    db = _scanned(fake_jellyfin, tmp_path)
    # Make m2 an old never-played title: drop family's resume position and age the dates.
    fake_jellyfin.items[FAMILY_MOVIES][1]["UserData"]["PlaybackPositionTicks"] = 0
    assert runner.invoke(app, ["scan", "--db", str(db)]).exit_code == 0
    with Store(db).session() as s:
        from datetime import UTC, datetime

        from jft.db.schema import Movie

        m2 = s.scalar(__import__("sqlalchemy").select(Movie).where(Movie.jellyfin_item_id == "m2"))
        m2.first_seen_at = datetime(2020, 1, 1, tzinfo=UTC)
        s.commit()
    before = runner.invoke(app, ["report", "--db", str(db), "--format", "json"])
    cats = {f["title"]: f["category"] for f in json.loads(before.stdout)["findings"]}
    assert cats["Movie m2"] == "never_played"

    kept = runner.invoke(app, ["keep", "Movie m2", "--reason", "family", "--db", str(db)])
    assert kept.exit_code == 0, kept.output
    after = runner.invoke(app, ["report", "--db", str(db), "--format", "json"])
    row = next(f for f in json.loads(after.stdout)["findings"] if f["title"] == "Movie m2")
    assert (
        row["category"] == "protected"
        and row["reasons"] == "keep"
        and "family" in row["explanation"]
    )

    assert runner.invoke(app, ["unkeep", "Movie m2", "--db", str(db)]).exit_code == 0
    snoozed = runner.invoke(app, ["snooze", "m2", "--days", "30", "--db", str(db)])
    assert snoozed.exit_code == 0 and "Snoozed Movie m2" in snoozed.output
    final = runner.invoke(app, ["report", "--db", str(db), "--format", "json"])
    row = next(f for f in json.loads(final.stdout)["findings"] if f["title"] == "Movie m2")
    assert row["reasons"] == "snooze"
    del ADMIN_MOVIES  # silence unused import


def test_keep_rejects_unknown_and_ambiguous_titles(fake_jellyfin, jellyfin_env, tmp_path):
    db = _scanned(fake_jellyfin, tmp_path)
    unknown = runner.invoke(app, ["keep", "Nope", "--db", str(db)])
    assert unknown.exit_code == 2 and "No movie titled 'Nope'" in unknown.output
    partial = runner.invoke(app, ["keep", "Movie m", "--db", str(db)])
    assert partial.exit_code == 2 and "Did you mean" in partial.output


def test_snooze_needs_exactly_one_duration(fake_jellyfin, jellyfin_env, tmp_path):
    db = _scanned(fake_jellyfin, tmp_path)
    assert runner.invoke(app, ["snooze", "m1", "--db", str(db)]).exit_code == 2
    both = runner.invoke(
        app, ["snooze", "m1", "--days", "3", "--until", "2027-01-01", "--db", str(db)]
    )
    assert both.exit_code == 2
    bad = runner.invoke(app, ["snooze", "m1", "--until", "soon", "--db", str(db)])
    assert bad.exit_code == 2 and "YYYY-MM-DD" in bad.output
