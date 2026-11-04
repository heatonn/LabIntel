"""Connection settings (from the environment / .env) and the cleanup policy (from YAML)."""

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Secrets and connection details. Never stored in Git or in the policy file."""

    model_config = SettingsConfigDict(env_prefix="JELLYFIN_", env_file=".env", extra="ignore")

    url: HttpUrl | None = None
    api_key: SecretStr | None = None


class RadarrInstance(BaseModel):
    name: str
    url: HttpUrl
    api_key: SecretStr


class RadarrSettings(BaseSettings):
    """Two optional Radarr instances: RADARR_HD_* and RADARR_4K_*. Either may be absent."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    hd_url: HttpUrl | None = Field(default=None, validation_alias="RADARR_HD_URL")
    hd_api_key: SecretStr | None = Field(default=None, validation_alias="RADARR_HD_API_KEY")
    uhd_url: HttpUrl | None = Field(default=None, validation_alias="RADARR_4K_URL")
    uhd_api_key: SecretStr | None = Field(default=None, validation_alias="RADARR_4K_API_KEY")

    def instances(self) -> list[RadarrInstance]:
        """The configured instances, in order. A URL without a key (or vice versa) is an error."""
        found: list[RadarrInstance] = []
        for name, url, key in (
            ("hd", self.hd_url, self.hd_api_key),
            ("4k", self.uhd_url, self.uhd_api_key),
        ):
            if url is None and key is None:
                continue
            if url is None or key is None:
                raise ValueError(
                    f"RADARR_{name.upper()}_URL and RADARR_{name.upper()}_API_KEY must both be set"
                )
            found.append(RadarrInstance(name=name, url=url, api_key=key))
        return found


class SonarrSettings(BaseSettings):
    """One optional Sonarr instance (it manages both the Shows and Anime libraries)."""

    model_config = SettingsConfigDict(env_prefix="SONARR_", env_file=".env", extra="ignore")

    url: HttpUrl | None = None
    api_key: SecretStr | None = None

    def configured(self) -> bool:
        if self.url is None and self.api_key is None:
            return False
        if self.url is None or self.api_key is None:
            raise ValueError("SONARR_URL and SONARR_API_KEY must both be set")
        return True


class Policy(BaseModel):
    """Versioned cleanup policy. Keys are toolkit settings, not Jellyfin options."""

    model_config = ConfigDict(extra="forbid")

    policy_version: int = Field(ge=1)
    inactivity_months: int = Field(default=6, ge=1)
    # An addition nobody has watched is protected only this long after it arrived
    # (decision 0015). Anything watched is judged by the inactivity window instead.
    unwatched_grace_months: int = Field(default=3, ge=1)
    # Library names to scan. "all" means every library whose type is "movies".
    # A mixed-content library is scanned only when named here (Movie items only).
    libraries: Literal["all"] | list[str] = "all"
    user_scope: Literal["all"] | list[str] = "all"
    # 4K files (2160p or taller) cost far more space, so they get a shorter window.
    uhd_inactivity_months: int = Field(default=3, ge=1)
    uhd_min_height: int = Field(default=2160, ge=1)
    # Shows (V0.2). A user's engagement with a season counts only once they have played this
    # many of its episodes (or all of a shorter season): watching the pilot and leaving is
    # sampling, not viewing. First seasons keep longer; a last season is protected while it
    # aired recently or is still airing.
    season_min_episodes_played: int = Field(default=3, ge=1)
    first_season_inactivity_months: int = Field(default=12, ge=1)
    last_season_recent_air_months: int = Field(default=6, ge=1)
    large_season_gib: float | None = Field(default=50.0, ge=0)
    # Sonarr reports IMDb-scale vote counts (median 28k on this server, Breaking Bad 2.7M),
    # so series have their own popularity threshold; null disables it.
    series_popular_min_votes: int | None = Field(default=200_000, ge=0)
    sonarr_keep_tag: str = "keep"
    sonarr_deletion_tag: str = "deletion"
    sonarr_need_transcode_tag: str = "needtranscode"
    sonarr_transcoded_tags: list[str] = Field(
        default_factory=lambda: ["transcoded", "transcodedgoodqual"]
    )
    protect_favorites: bool = True
    protect_in_progress: bool = True
    # Popular online = likely to be watched later, so keep it (decision 0006). Either
    # threshold alone protects; set one to null to disable that half.
    popular_min_votes: int | None = Field(default=5000, ge=0)
    popular_min_popularity: float | None = Field(default=50.0, ge=0)
    # Radarr tag names the toolkit reads (keep) and, from V0.1.1, writes (decision 0005).
    radarr_keep_tag: str = "keep"
    radarr_deletion_tag: str = "deletion"
    radarr_transcode_tag: str = "transcode"
    max_evidence_age_hours: int = Field(default=48, ge=1)


def load_policy(path: Path) -> Policy:
    with path.open(encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return Policy.model_validate(data)
