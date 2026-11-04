"""sonarr series and seasons

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-03 17:24:37.597530
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "sonarr_runs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("scan_id", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("version", sa.String(), nullable=True),
        sa.Column("series_count", sa.Integer(), nullable=False),
        sa.Column("season_count", sa.Integer(), nullable=False),
        sa.Column("error", sa.String(), nullable=True),
        sa.Column("fetched_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["scan_id"],
            ["scan_runs.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("scan_id"),
    )
    op.create_table(
        "sonarr_series",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("sonarr_id", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("year", sa.Integer(), nullable=True),
        sa.Column("tvdb_id", sa.Integer(), nullable=True),
        sa.Column("imdb_id", sa.String(), nullable=True),
        sa.Column("path", sa.String(), nullable=True),
        sa.Column("series_type", sa.String(), nullable=True),
        sa.Column("status", sa.String(), nullable=True),
        sa.Column("ended", sa.Boolean(), nullable=False),
        sa.Column("monitored", sa.Boolean(), nullable=False),
        sa.Column("added_at", sa.DateTime(), nullable=True),
        sa.Column("added_raw", sa.String(), nullable=True),
        sa.Column("tags", sa.JSON(), nullable=True),
        sa.Column("votes", sa.Integer(), nullable=True),
        sa.Column("rating", sa.Float(), nullable=True),
        sa.Column("last_season_number", sa.Integer(), nullable=True),
        sa.Column("first_seen_at", sa.DateTime(), nullable=False),
        sa.Column("last_seen_scan_id", sa.Integer(), nullable=True),
        sa.Column("missing_since", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["last_seen_scan_id"],
            ["scan_runs.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("sonarr_id"),
    )
    with op.batch_alter_table("sonarr_series", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_sonarr_series_imdb_id"), ["imdb_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_sonarr_series_tvdb_id"), ["tvdb_id"], unique=False)

    op.create_table(
        "sonarr_seasons",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("sonarr_series_id", sa.Integer(), nullable=False),
        sa.Column("season_number", sa.Integer(), nullable=False),
        sa.Column("monitored", sa.Boolean(), nullable=False),
        sa.Column("episode_count", sa.Integer(), nullable=False),
        sa.Column("total_episode_count", sa.Integer(), nullable=False),
        sa.Column("episode_file_count", sa.Integer(), nullable=False),
        sa.Column("size_on_disk", sa.Integer(), nullable=False),
        sa.Column("previous_airing", sa.DateTime(), nullable=True),
        sa.Column("next_airing", sa.DateTime(), nullable=True),
        sa.Column("earliest_file_added_at", sa.DateTime(), nullable=True),
        sa.Column("latest_file_added_at", sa.DateTime(), nullable=True),
        sa.Column("files_observed", sa.Boolean(), nullable=False),
        sa.Column("last_seen_scan_id", sa.Integer(), nullable=True),
        sa.Column("missing_since", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["last_seen_scan_id"],
            ["scan_runs.id"],
        ),
        sa.ForeignKeyConstraint(
            ["sonarr_series_id"],
            ["sonarr_series.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("sonarr_series_id", "season_number"),
    )
    with op.batch_alter_table("sonarr_seasons", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_sonarr_seasons_sonarr_series_id"), ["sonarr_series_id"], unique=False
        )


def downgrade() -> None:
    with op.batch_alter_table("sonarr_seasons", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_sonarr_seasons_sonarr_series_id"))

    op.drop_table("sonarr_seasons")
    with op.batch_alter_table("sonarr_series", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_sonarr_series_tvdb_id"))
        batch_op.drop_index(batch_op.f("ix_sonarr_series_imdb_id"))

    op.drop_table("sonarr_series")
    op.drop_table("sonarr_runs")
