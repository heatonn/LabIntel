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
    # Shows (V0.2, revised 24 Nov 2026, decision 0016). A show is judged as a unit: a season
    # is kept only while someone is *actively watching* it or an earlier season; otherwise
    # the whole show, first season included, is a candidate at once.
    # A user has *watched* a season (history) at `season_min_episodes_played` played episodes
    # or all of a shorter season; fewer is sampling. A user is *actively watching* a season
    # when their latest play in it is inside `inactivity_months` and they played at least
    # `active_min_episodes_played` of its episodes, or have a resume position in it.
    season_min_episodes_played: int = Field(default=3, ge=1)
    active_min_episodes_played: int = Field(default=1, ge=1)
    # Seasons kept ahead of a watcher: on S2 with 1, S2 and S3 stay and S4+ go; Jellyseerr
    # re-requests the next one as they finish (owner, 24 Nov 2026).
    seasons_kept_ahead: int = Field(default=1, ge=0)
    # true: any actively watched season keeps the whole show, every season before and after.
    # false: only the watched season and `seasons_kept_ahead` after it stay (owner, 28 Nov).
    keep_whole_show_when_watched: bool = False
    large_season_gib: float | None = Field(default=50.0, ge=0)
    # A Jellyfin collection the users can browse, for what is about to leave (decision 0017).
    # null disables `jft collection`. The collection runs this many months ahead of the
    # marks: every window is shortened by it, so a title appears there a month before the
    # rules make it a candidate, and people get that month to watch it (owner, 25 Nov 2026).
    jellyfin_leaving_soon_collection: str | None = "Leaving Soon"
    leaving_soon_warning_months: int = Field(default=1, ge=0)
    # Sonarr reports IMDb-scale vote counts (median 28k on this server, Breaking Bad 2.7M),
    # so series have their own popularity threshold. Off by default since 0016: a show nobody
    # is watching goes however popular it is; set a number to bring the hold back.
    series_popular_min_votes: int | None = Field(default=None, ge=0)
    sonarr_keep_tag: str = "keep"
    sonarr_deletion_tag: str = "deletion"
    sonarr_need_transcode_tag: str = "needtranscode"
    sonarr_transcoded_tags: list[str] = Field(
        default_factory=lambda: ["transcoded", "transcodedgoodqual"]
    )
    protect_favorites: bool = True
    protect_in_progress: bool = True
    # Jellyfin usernames (or user ids) whose watchlist protects a title: anything on the
    # watchlist of someone named here is never a candidate (decision 0019). On this server
    # a watchlist is the per-user "Likes" flag the Jellyfin Enhanced plugin sets.
    protect_watchlist_users: list[str] = Field(default_factory=list)
    # Usernames whose watch history protects, however long ago it was (decision 0020).
    # `protect_watched_users`: what they watched completely (a movie played through; every
    # episode of a season). `protect_partially_watched_users`: what they started and did
    # not finish, kept with no time limit.
    protect_watched_users: list[str] = Field(default_factory=list)
    protect_partially_watched_users: list[str] = Field(default_factory=list)
    # Popular online = likely to be watched later, so keep it (decision 0006). Either
    # threshold alone protects; set one to null to disable that half. `protect_popular`
    # false switches the rule off for movies and shows alike, whatever the thresholds say
    # (owner, 27 Nov 2026).
    protect_popular: bool = True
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
