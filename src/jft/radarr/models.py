"""Pydantic models for the parts of the Radarr v3 API the toolkit reads.

Radarr sends camelCase (`tmdbId`, `dateAdded`); fields here are snake_case with the alias
generated. Unknown fields are ignored. Timestamps stay raw strings; `jft.radarr.fetch`
normalises them.
"""

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel


class RadarrModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="ignore")


class SystemStatus(RadarrModel):
    app_name: str = "Radarr"
    instance_name: str | None = None
    version: str


class QualityName(RadarrModel):
    id: int | None = None
    name: str | None = None
    resolution: int | None = None


class Quality(RadarrModel):
    quality: QualityName = Field(default_factory=QualityName)


class MovieFile(RadarrModel):
    id: int
    path: str | None = None
    relative_path: str | None = None
    size: int | None = None
    date_added: str | None = None
    quality: Quality = Field(default_factory=Quality)


class Rating(RadarrModel):
    votes: int | None = None
    value: float | None = None


class Ratings(RadarrModel):
    tmdb: Rating = Field(default_factory=Rating)
    imdb: Rating = Field(default_factory=Rating)


class Tag(RadarrModel):
    id: int
    label: str


class Movie(RadarrModel):
    id: int
    title: str
    year: int | None = None
    tmdb_id: int | None = None
    imdb_id: str | None = None
    added: str | None = None
    monitored: bool = False
    has_file: bool = False
    size_on_disk: int | None = None
    path: str | None = None
    quality_profile_id: int | None = None
    tags: list[int] = Field(default_factory=list)  # tag ids; labels come from /api/v3/tag
    popularity: float | None = None  # TMDB popularity, as Radarr reports it
    ratings: Ratings = Field(default_factory=Ratings)
    movie_file: MovieFile | None = None
