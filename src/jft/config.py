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


class Policy(BaseModel):
    """Versioned cleanup policy. Keys are toolkit settings, not Jellyfin options."""

    model_config = ConfigDict(extra="forbid")

    policy_version: int = Field(ge=1)
    inactivity_months: int = Field(default=6, ge=1)
    # Library names to scan. "all" means every library whose type is "movies".
    # A mixed-content library is scanned only when named here (Movie items only).
    libraries: Literal["all"] | list[str] = "all"
    user_scope: Literal["all"] | list[str] = "all"
    protect_favorites: bool = True
    protect_in_progress: bool = True
    max_evidence_age_hours: int = Field(default=48, ge=1)


def load_policy(path: Path) -> Policy:
    with path.open(encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return Policy.model_validate(data)
