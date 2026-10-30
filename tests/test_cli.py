from pathlib import Path

from typer.testing import CliRunner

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
