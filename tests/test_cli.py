import json
from pathlib import Path

from typer.testing import CliRunner

from conftest import movie_item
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
    monkeypatch.delenv("JELLYFIN_URL", raising=False)
    monkeypatch.delenv("JELLYFIN_API_KEY", raising=False)
    result = runner.invoke(app, ["check"])
    assert result.exit_code == 2
    assert "JELLYFIN_URL" in result.output


def test_scan_requires_dry_run_until_milestone_2(fake_jellyfin, jellyfin_env):
    result = runner.invoke(app, ["scan"])
    assert result.exit_code == 2
    assert fake_jellyfin.router.calls.call_count == 0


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
