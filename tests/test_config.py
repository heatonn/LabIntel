from pathlib import Path

import pytest
from pydantic import ValidationError

from jft.config import Policy, Settings, load_policy

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_repo_policy_file_loads():
    """The repo's policy.yaml must load: every key known, every value in bounds. Its values
    are the owner's to tune, so this test does not pin them (it used to, and failed each
    time a knob was turned); it only checks the relations the rules rely on."""
    policy = load_policy(REPO_ROOT / "policy.yaml")
    assert policy.policy_version == 1
    assert policy.unwatched_grace_months <= policy.inactivity_months
    assert policy.active_min_episodes_played <= policy.season_min_episodes_played
    assert isinstance(policy.protect_popular, bool)
    assert isinstance(policy.keep_whole_show_when_watched, bool)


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


def test_show_policy_keys_have_defaults_and_bounds():
    policy = Policy.model_validate({"policy_version": 1})
    assert policy.season_min_episodes_played == 3
    assert policy.active_min_episodes_played == 1
    assert policy.large_season_gib == 50.0
    with pytest.raises(ValidationError):  # the keys 0016 retired are not silently accepted
        Policy.model_validate({"policy_version": 1, "first_season_inactivity_months": 9})
    assert policy.sonarr_transcoded_tags == ["transcoded", "transcodedgoodqual"]
    with pytest.raises(ValidationError):
        Policy.model_validate({"policy_version": 1, "season_min_episodes_played": 0})
