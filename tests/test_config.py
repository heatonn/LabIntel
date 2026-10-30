from pathlib import Path

import pytest
from pydantic import ValidationError

from jft.config import Policy, Settings, load_policy

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_repo_policy_file_loads():
    policy = load_policy(REPO_ROOT / "policy.yaml")
    assert policy.policy_version == 1
    assert policy.inactivity_months == 6
    assert policy.user_scope == "all"


def test_unknown_policy_key_is_rejected():
    with pytest.raises(ValidationError):
        Policy.model_validate({"policy_version": 1, "inactivty_months": 6})


def test_inactivity_window_must_be_positive():
    with pytest.raises(ValidationError):
        Policy.model_validate({"policy_version": 1, "inactivity_months": 0})


def test_settings_read_environment(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)  # keep a developer's real .env out of the test
    monkeypatch.setenv("JELLYFIN_URL", "http://jellyfin.test:8096")
    monkeypatch.setenv("JELLYFIN_API_KEY", "not-a-real-key")

    settings = Settings()

    assert str(settings.url) == "http://jellyfin.test:8096/"
    assert settings.api_key.get_secret_value() == "not-a-real-key"
    assert "not-a-real-key" not in repr(settings)
