from pathlib import Path

import pytest
from pydantic import ValidationError

from jft.config import Policy, Settings, load_policy

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_repo_policy_file_loads():
    policy = load_policy(REPO_ROOT / "policy.yaml")
    assert policy.policy_version == 1
    # The owner's windows (decisions 0013, 0015, 0016): 4-month window, 2-month grace, shows
    # kept only while watched (popularity off for shows, no first-season tier).
    assert policy.inactivity_months == 4 and policy.unwatched_grace_months == 2
    assert policy.popular_min_votes == 13_400 and policy.series_popular_min_votes is None
    assert policy.active_min_episodes_played == 1 and policy.season_min_episodes_played == 3
    assert policy.seasons_kept_ahead == 1 and policy.keep_whole_show_when_watched is False
    assert policy.jellyfin_leaving_soon_collection == "Leaving Soon"
    assert policy.leaving_soon_warning_months == 1
    assert policy.protect_popular is True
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
    assert policy.active_min_episodes_played == 1
    assert policy.large_season_gib == 50.0
    with pytest.raises(ValidationError):  # the keys 0016 retired are not silently accepted
        Policy.model_validate({"policy_version": 1, "first_season_inactivity_months": 9})
    assert policy.sonarr_transcoded_tags == ["transcoded", "transcodedgoodqual"]
    with pytest.raises(ValidationError):
        Policy.model_validate({"policy_version": 1, "season_min_episodes_played": 0})
