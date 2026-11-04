"""sonarr season actions journal and season exclusions

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-04 05:30:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "sonarr_season_actions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("scan_id", sa.Integer(), nullable=True),
        sa.Column("sonarr_id", sa.Integer(), nullable=False),
        sa.Column("series_id", sa.Integer(), nullable=True),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("season_number", sa.Integer(), nullable=True),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("tag", sa.String(), nullable=True),
        sa.Column("category", sa.String(), nullable=True),
        sa.Column("explanation", sa.String(), nullable=True),
        sa.Column("toolkit_version", sa.String(), nullable=False),
        sa.Column("ok", sa.Boolean(), nullable=False),
        sa.Column("error", sa.String(), nullable=True),
        sa.ForeignKeyConstraint(["scan_id"], ["scan_runs.id"]),
        sa.ForeignKeyConstraint(["series_id"], ["series.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("sonarr_season_actions", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_sonarr_season_actions_created_at"), ["created_at"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_sonarr_season_actions_series_id"), ["series_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_sonarr_season_actions_sonarr_id"), ["sonarr_id"], unique=False
        )

    op.create_table(
        "season_exclusions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("season_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("reason", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column("removed_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["season_id"], ["seasons.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("season_exclusions", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_season_exclusions_season_id"), ["season_id"], unique=False
        )


def downgrade() -> None:
    with op.batch_alter_table("season_exclusions", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_season_exclusions_season_id"))
    op.drop_table("season_exclusions")
    with op.batch_alter_table("sonarr_season_actions", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_sonarr_season_actions_sonarr_id"))
        batch_op.drop_index(batch_op.f("ix_sonarr_season_actions_series_id"))
        batch_op.drop_index(batch_op.f("ix_sonarr_season_actions_created_at"))
    op.drop_table("sonarr_season_actions")
