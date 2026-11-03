"""Pydantic models for the parts of the Jellyfin API the toolkit reads.

Field names are snake_case; Jellyfin's PascalCase names are generated as aliases.
Unknown fields are ignored so a server upgrade that adds fields doesn't break parsing.
Timestamps stay raw strings here; jft.scan normalizes them.
"""

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_pascal


class JellyfinModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_pascal, populate_by_name=True, extra="ignore")


class SystemInfo(JellyfinModel):
    id: str
    server_name: str
    version: str


class UserPolicy(JellyfinModel):
    is_administrator: bool = False
    is_disabled: bool = False
    enable_all_folders: bool = False
    enabled_folders: list[str] = Field(default_factory=list)


class User(JellyfinModel):
    id: str
    name: str
    policy: UserPolicy = Field(default_factory=UserPolicy)

    def can_access(self, library_id: str) -> bool:
        return self.policy.enable_all_folders or library_id in self.policy.enabled_folders


class VirtualFolder(JellyfinModel):
    name: str
    item_id: str
    collection_type: str | None = None
    locations: list[str] = Field(default_factory=list)


class MediaStream(JellyfinModel):
    type: str
    codec: str | None = None
    width: int | None = None
    height: int | None = None
    language: str | None = None


class MediaSource(JellyfinModel):
    id: str
    path: str | None = None
    size: int | None = None
    container: str | None = None
    media_streams: list[MediaStream] = Field(default_factory=list)


class UserItemData(JellyfinModel):
    played: bool = False
    play_count: int = 0
    is_favorite: bool = False
    playback_position_ticks: int = 0
    last_played_date: str | None = None


class MovieItem(JellyfinModel):
    id: str
    name: str
    production_year: int | None = None
    date_created: str | None = None
    path: str | None = None
    location_type: str | None = None
    provider_ids: dict[str, str | None] = Field(default_factory=dict)
    media_sources: list[MediaSource] = Field(default_factory=list)
    user_data: UserItemData | None = None


class ItemsPage(JellyfinModel):
    items: list[MovieItem] = Field(default_factory=list)
    total_record_count: int = 0
    start_index: int = 0
