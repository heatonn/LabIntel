"""initial schema

Revision ID: 0001
Revises:
Create Date: 2026-11-03 13:46:27.819316
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "scan_runs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("fetched_at", sa.DateTime(), nullable=True),
        sa.Column("jellyfin_version", sa.String(), nullable=True),
        sa.Column("toolkit_version", sa.String(), nullable=False),
        sa.Column("coverage", sa.JSON(), nullable=False),
        sa.Column("warnings", sa.JSON(), nullable=False),
        sa.Column("movie_count", sa.Integer(), nullable=False),
        sa.Column("state_count", sa.Integer(), nullable=False),
        sa.Column("error", sa.String(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("scan_runs", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_scan_runs_status"), ["status"], unique=False)

    op.create_table(
        "libraries",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("jellyfin_id", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("last_seen_scan_id", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(
            ["last_seen_scan_id"],
            ["scan_runs.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("jellyfin_id"),
    )
    op.create_table(
        "movies",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("jellyfin_item_id", sa.String(), nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("year", sa.Integer(), nullable=True),
        sa.Column("provider_ids", sa.JSON(), nullable=False),
        sa.Column("location_type", sa.String(), nullable=True),
        sa.Column("date_created", sa.DateTime(), nullable=True),
        sa.Column("date_created_raw", sa.String(), nullable=True),
        sa.Column("first_seen_at", sa.DateTime(), nullable=False),
        sa.Column("last_seen_scan_id", sa.Integer(), nullable=True),
        sa.Column("missing_since", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["last_seen_scan_id"],
            ["scan_runs.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("jellyfin_item_id"),
    )
    with op.batch_alter_table("movies", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_movies_date_created"), ["date_created"], unique=False)
        batch_op.create_index(
            batch_op.f("ix_movies_missing_since"), ["missing_since"], unique=False
        )

    op.create_table(
        "radarr_runs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("scan_id", sa.Integer(), nullable=False),
        sa.Column("instance", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("version", sa.String(), nullable=True),
        sa.Column("movie_count", sa.Integer(), nullable=False),
        sa.Column("matched_count", sa.Integer(), nullable=False),
        sa.Column("error", sa.String(), nullable=True),
        sa.Column("fetched_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["scan_id"],
            ["scan_runs.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("scan_id", "instance"),
    )
    with op.batch_alter_table("radarr_runs", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_radarr_runs_scan_id"), ["scan_id"], unique=False)

    op.create_table(
        "servers",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("jellyfin_id", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("version", sa.String(), nullable=False),
        sa.Column("last_seen_scan_id", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(
            ["last_seen_scan_id"],
            ["scan_runs.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("jellyfin_id"),
    )
    op.create_table(
        "users",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("jellyfin_id", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("is_administrator", sa.Boolean(), nullable=False),
        sa.Column("is_disabled", sa.Boolean(), nullable=False),
        sa.Column("first_seen_at", sa.DateTime(), nullable=False),
        sa.Column("last_seen_scan_id", sa.Integer(), nullable=True),
        sa.Column("missing_since", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["last_seen_scan_id"],
            ["scan_runs.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("jellyfin_id"),
    )
    op.create_table(
        "exclusions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("movie_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("reason", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column("removed_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["movie_id"],
            ["movies.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("exclusions", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_exclusions_movie_id"), ["movie_id"], unique=False)

    op.create_table(
        "media_sources",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("movie_id", sa.Integer(), nullable=False),
        sa.Column("jellyfin_source_id", sa.String(), nullable=False),
        sa.Column("path", sa.String(), nullable=True),
        sa.Column("size_bytes", sa.Integer(), nullable=True),
        sa.Column("container", sa.String(), nullable=True),
        sa.Column("video_codec", sa.String(), nullable=True),
        sa.Column("width", sa.Integer(), nullable=True),
        sa.Column("height", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(
            ["movie_id"],
            ["movies.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("movie_id", "jellyfin_source_id"),
    )
    with op.batch_alter_table("media_sources", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_media_sources_movie_id"), ["movie_id"], unique=False)
        batch_op.create_index(
            batch_op.f("ix_media_sources_size_bytes"), ["size_bytes"], unique=False
        )

    op.create_table(
        "movie_libraries",
        sa.Column("movie_id", sa.Integer(), nullable=False),
        sa.Column("library_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["library_id"],
            ["libraries.id"],
        ),
        sa.ForeignKeyConstraint(
            ["movie_id"],
            ["movies.id"],
        ),
        sa.PrimaryKeyConstraint("movie_id", "library_id"),
    )
    op.create_table(
        "radarr_movies",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("instance", sa.String(), nullable=False),
        sa.Column("radarr_id", sa.Integer(), nullable=False),
        sa.Column("movie_id", sa.Integer(), nullable=True),
        sa.Column("matched_by", sa.String(), nullable=True),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("year", sa.Integer(), nullable=True),
        sa.Column("tmdb_id", sa.Integer(), nullable=True),
        sa.Column("imdb_id", sa.String(), nullable=True),
        sa.Column("added_at", sa.DateTime(), nullable=True),
        sa.Column("added_raw", sa.String(), nullable=True),
        sa.Column("monitored", sa.Boolean(), nullable=False),
        sa.Column("has_file", sa.Boolean(), nullable=False),
        sa.Column("size_on_disk", sa.Integer(), nullable=True),
        sa.Column("file_path", sa.String(), nullable=True),
        sa.Column("file_size", sa.Integer(), nullable=True),
        sa.Column("file_added_at", sa.DateTime(), nullable=True),
        sa.Column("file_added_raw", sa.String(), nullable=True),
        sa.Column("quality_name", sa.String(), nullable=True),
        sa.Column("resolution", sa.Integer(), nullable=True),
        sa.Column("first_seen_at", sa.DateTime(), nullable=False),
        sa.Column("last_seen_scan_id", sa.Integer(), nullable=True),
        sa.Column("missing_since", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["last_seen_scan_id"],
            ["scan_runs.id"],
        ),
        sa.ForeignKeyConstraint(
            ["movie_id"],
            ["movies.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("instance", "radarr_id"),
    )
    with op.batch_alter_table("radarr_movies", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_radarr_movies_file_added_at"), ["file_added_at"], unique=False
        )
        batch_op.create_index(batch_op.f("ix_radarr_movies_imdb_id"), ["imdb_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_radarr_movies_movie_id"), ["movie_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_radarr_movies_tmdb_id"), ["tmdb_id"], unique=False)

    op.create_table(
        "user_item_states",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("movie_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("played", sa.Boolean(), nullable=False),
        sa.Column("play_count", sa.Integer(), nullable=False),
        sa.Column("is_favorite", sa.Boolean(), nullable=False),
        sa.Column("resume_ticks", sa.Integer(), nullable=False),
        sa.Column("last_played_at", sa.DateTime(), nullable=True),
        sa.Column("last_played_raw", sa.String(), nullable=True),
        sa.Column("observed_at", sa.DateTime(), nullable=False),
        sa.Column("scan_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["movie_id"],
            ["movies.id"],
        ),
        sa.ForeignKeyConstraint(
            ["scan_id"],
            ["scan_runs.id"],
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("movie_id", "user_id"),
    )
    with op.batch_alter_table("user_item_states", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_user_item_states_last_played_at"), ["last_played_at"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_user_item_states_movie_id"), ["movie_id"], unique=False
        )
        batch_op.create_index(batch_op.f("ix_user_item_states_user_id"), ["user_id"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("user_item_states", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_user_item_states_user_id"))
        batch_op.drop_index(batch_op.f("ix_user_item_states_movie_id"))
        batch_op.drop_index(batch_op.f("ix_user_item_states_last_played_at"))

    op.drop_table("user_item_states")
    with op.batch_alter_table("radarr_movies", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_radarr_movies_tmdb_id"))
        batch_op.drop_index(batch_op.f("ix_radarr_movies_movie_id"))
        batch_op.drop_index(batch_op.f("ix_radarr_movies_imdb_id"))
        batch_op.drop_index(batch_op.f("ix_radarr_movies_file_added_at"))

    op.drop_table("radarr_movies")
    op.drop_table("movie_libraries")
    with op.batch_alter_table("media_sources", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_media_sources_size_bytes"))
        batch_op.drop_index(batch_op.f("ix_media_sources_movie_id"))

    op.drop_table("media_sources")
    with op.batch_alter_table("exclusions", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_exclusions_movie_id"))

    op.drop_table("exclusions")
    op.drop_table("users")
    op.drop_table("servers")
    with op.batch_alter_table("radarr_runs", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_radarr_runs_scan_id"))

    op.drop_table("radarr_runs")
    with op.batch_alter_table("movies", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_movies_missing_since"))
        batch_op.drop_index(batch_op.f("ix_movies_date_created"))

    op.drop_table("movies")
    op.drop_table("libraries")
    with op.batch_alter_table("scan_runs", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_scan_runs_status"))

    op.drop_table("scan_runs")
