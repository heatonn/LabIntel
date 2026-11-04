"""jellyfin series seasons episodes

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-03 17:59:03.674638
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "series",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("jellyfin_id", sa.String(), nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("year", sa.Integer(), nullable=True),
        sa.Column("provider_ids", sa.JSON(), nullable=False),
        sa.Column("path", sa.String(), nullable=True),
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
        sa.UniqueConstraint("jellyfin_id"),
    )
    with op.batch_alter_table("series", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_series_missing_since"), ["missing_since"], unique=False
        )

    op.create_table(
        "shows_runs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("scan_id", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("fetched_at", sa.DateTime(), nullable=False),
        sa.Column("coverage", sa.JSON(), nullable=False),
        sa.Column("warnings", sa.JSON(), nullable=False),
        sa.Column("series_count", sa.Integer(), nullable=False),
        sa.Column("episode_count", sa.Integer(), nullable=False),
        sa.Column("state_count", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["scan_id"],
            ["scan_runs.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("scan_id"),
    )
    op.create_table(
        "seasons",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("jellyfin_id", sa.String(), nullable=False),
        sa.Column("series_id", sa.Integer(), nullable=False),
        sa.Column("season_number", sa.Integer(), nullable=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("last_seen_scan_id", sa.Integer(), nullable=True),
        sa.Column("missing_since", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["last_seen_scan_id"],
            ["scan_runs.id"],
        ),
        sa.ForeignKeyConstraint(
            ["series_id"],
            ["series.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("jellyfin_id"),
    )
    with op.batch_alter_table("seasons", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_seasons_series_id"), ["series_id"], unique=False)

    op.create_table(
        "series_libraries",
        sa.Column("series_id", sa.Integer(), nullable=False),
        sa.Column("library_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["library_id"],
            ["libraries.id"],
        ),
        sa.ForeignKeyConstraint(
            ["series_id"],
            ["series.id"],
        ),
        sa.PrimaryKeyConstraint("series_id", "library_id"),
    )
    op.create_table(
        "user_series_states",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("series_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("is_favorite", sa.Boolean(), nullable=False),
        sa.Column("played_percentage", sa.Float(), nullable=True),
        sa.Column("unplayed_item_count", sa.Integer(), nullable=True),
        sa.Column("observed_at", sa.DateTime(), nullable=False),
        sa.Column("scan_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["scan_id"],
            ["scan_runs.id"],
        ),
        sa.ForeignKeyConstraint(
            ["series_id"],
            ["series.id"],
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("series_id", "user_id"),
    )
    with op.batch_alter_table("user_series_states", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_user_series_states_series_id"), ["series_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_user_series_states_user_id"), ["user_id"], unique=False
        )

    op.create_table(
        "episodes",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("jellyfin_id", sa.String(), nullable=False),
        sa.Column("series_id", sa.Integer(), nullable=False),
        sa.Column("season_id", sa.Integer(), nullable=True),
        sa.Column("season_number", sa.Integer(), nullable=True),
        sa.Column("episode_number", sa.Integer(), nullable=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("premiere_date", sa.DateTime(), nullable=True),
        sa.Column("date_created", sa.DateTime(), nullable=True),
        sa.Column("first_seen_at", sa.DateTime(), nullable=False),
        sa.Column("last_seen_scan_id", sa.Integer(), nullable=True),
        sa.Column("missing_since", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["last_seen_scan_id"],
            ["scan_runs.id"],
        ),
        sa.ForeignKeyConstraint(
            ["season_id"],
            ["seasons.id"],
        ),
        sa.ForeignKeyConstraint(
            ["series_id"],
            ["series.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("jellyfin_id"),
    )
    with op.batch_alter_table("episodes", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_episodes_season_id"), ["season_id"], unique=False)
        batch_op.create_index(
            batch_op.f("ix_episodes_season_number"), ["season_number"], unique=False
        )
        batch_op.create_index(batch_op.f("ix_episodes_series_id"), ["series_id"], unique=False)

    op.create_table(
        "user_episode_states",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("episode_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("played", sa.Boolean(), nullable=False),
        sa.Column("play_count", sa.Integer(), nullable=False),
        sa.Column("resume_ticks", sa.Integer(), nullable=False),
        sa.Column("last_played_at", sa.DateTime(), nullable=True),
        sa.Column("last_played_raw", sa.String(), nullable=True),
        sa.Column("observed_at", sa.DateTime(), nullable=False),
        sa.Column("scan_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["episode_id"],
            ["episodes.id"],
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
        sa.UniqueConstraint("episode_id", "user_id"),
    )
    with op.batch_alter_table("user_episode_states", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_user_episode_states_episode_id"), ["episode_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_user_episode_states_last_played_at"), ["last_played_at"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_user_episode_states_user_id"), ["user_id"], unique=False
        )

    with op.batch_alter_table("sonarr_series", schema=None) as batch_op:
        batch_op.add_column(sa.Column("series_id", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("matched_by", sa.String(), nullable=True))
        batch_op.create_index(batch_op.f("ix_sonarr_series_series_id"), ["series_id"], unique=False)
        batch_op.create_foreign_key("fk_sonarr_series_series_id", "series", ["series_id"], ["id"])


def downgrade() -> None:
    with op.batch_alter_table("sonarr_series", schema=None) as batch_op:
        batch_op.drop_constraint("fk_sonarr_series_series_id", type_="foreignkey")
        batch_op.drop_index(batch_op.f("ix_sonarr_series_series_id"))
        batch_op.drop_column("matched_by")
        batch_op.drop_column("series_id")

    with op.batch_alter_table("user_episode_states", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_user_episode_states_user_id"))
        batch_op.drop_index(batch_op.f("ix_user_episode_states_last_played_at"))
        batch_op.drop_index(batch_op.f("ix_user_episode_states_episode_id"))

    op.drop_table("user_episode_states")
    with op.batch_alter_table("episodes", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_episodes_series_id"))
        batch_op.drop_index(batch_op.f("ix_episodes_season_number"))
        batch_op.drop_index(batch_op.f("ix_episodes_season_id"))

    op.drop_table("episodes")
    with op.batch_alter_table("user_series_states", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_user_series_states_user_id"))
        batch_op.drop_index(batch_op.f("ix_user_series_states_series_id"))

    op.drop_table("user_series_states")
    op.drop_table("series_libraries")
    with op.batch_alter_table("seasons", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_seasons_series_id"))

    op.drop_table("seasons")
    op.drop_table("shows_runs")
    with op.batch_alter_table("series", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_series_missing_since"))

    op.drop_table("series")
