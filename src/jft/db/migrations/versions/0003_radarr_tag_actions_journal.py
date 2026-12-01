"""radarr tag actions journal

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-03 16:34:06.671994
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "radarr_tag_actions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("scan_id", sa.Integer(), nullable=True),
        sa.Column("instance", sa.String(), nullable=False),
        sa.Column("radarr_id", sa.Integer(), nullable=False),
        sa.Column("movie_id", sa.Integer(), nullable=True),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("tag", sa.String(), nullable=False),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("category", sa.String(), nullable=True),
        sa.Column("explanation", sa.String(), nullable=True),
        sa.Column("toolkit_version", sa.String(), nullable=False),
        sa.Column("ok", sa.Boolean(), nullable=False),
        sa.Column("error", sa.String(), nullable=True),
        sa.ForeignKeyConstraint(
            ["movie_id"],
            ["movies.id"],
        ),
        sa.ForeignKeyConstraint(
            ["scan_id"],
            ["scan_runs.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("radarr_tag_actions", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_radarr_tag_actions_created_at"), ["created_at"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_radarr_tag_actions_movie_id"), ["movie_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_radarr_tag_actions_radarr_id"), ["radarr_id"], unique=False
        )


def downgrade() -> None:
    with op.batch_alter_table("radarr_tag_actions", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_radarr_tag_actions_radarr_id"))
        batch_op.drop_index(batch_op.f("ix_radarr_tag_actions_movie_id"))
        batch_op.drop_index(batch_op.f("ix_radarr_tag_actions_created_at"))

    op.drop_table("radarr_tag_actions")
