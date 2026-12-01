"""Pydantic models for the parts of the Sonarr v3 API the toolkit reads.

camelCase in, snake_case out; unknown fields ignored; timestamps stay raw strings.
"""

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel


class SonarrModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="ignore")


class SystemStatus(SonarrModel):
    app_name: str = "Sonarr"
    instance_name: str | None = None
    version: str


class Tag(SonarrModel):
    id: int
    label: str


class Ratings(SonarrModel):
    votes: int | None = None
    value: float | None = None


class SeasonStatistics(SonarrModel):
    episode_file_count: int = 0
    episode_count: int = 0  # episodes that have aired
    total_episode_count: int = 0  # including unaired
    size_on_disk: int = 0
    previous_airing: str | None = None
    next_airing: str | None = None
    percent_of_episodes: float | None = None


class Season(SonarrModel):
    season_number: int
    monitored: bool = True
    statistics: SeasonStatistics = Field(default_factory=SeasonStatistics)


class Series(SonarrModel):
    id: int
    title: str
    year: int | None = None
    tvdb_id: int | None = None
    imdb_id: str | None = None
    title_slug: str | None = None
    path: str | None = None
    series_type: str | None = None  # standard / anime / daily
    status: str | None = None  # continuing / ended / upcoming
    ended: bool = False
    monitored: bool = False
    added: str | None = None
    tags: list[int] = Field(default_factory=list)
    ratings: Ratings = Field(default_factory=Ratings)
    seasons: list[Season] = Field(default_factory=list)


class EpisodeFile(SonarrModel):
    id: int
    series_id: int
    season_number: int
    path: str | None = None
    relative_path: str | None = None
    size: int | None = None
    date_added: str | None = None
