from pathlib import Path

import pytest
from pydantic import ValidationError

from jft.config import Policy, Settings, load_policy

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_repo_policy_file_loads():
    policy = load_policy(REPO_ROOT / "policy.yaml")
    assert policy.policy_version == 1
    # The owner's windows (decision 0013): transcode sooner than delete, first seasons longer.
    assert policy.inactivity_months == 4 and policy.first_season_inactivity_months == 9
    assert policy.unwatched_grace_months == 3
    assert policy.popular_min_votes == 13_400 and policy.series_popular_min_votes == 370_000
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


def test_show_policy_keys_have_defaults_and_bounds():
    policy = Policy.model_validate({"policy_version": 1})
    assert policy.season_min_episodes_played == 3
    assert policy.first_season_inactivity_months == 12
    assert policy.last_season_recent_air_months == 6
    assert policy.large_season_gib == 50.0
    assert policy.sonarr_transcoded_tags == ["transcoded", "transcodedgoodqual"]
    with pytest.raises(ValidationError):
        Policy.model_validate({"policy_version": 1, "season_min_episodes_played": 0})
