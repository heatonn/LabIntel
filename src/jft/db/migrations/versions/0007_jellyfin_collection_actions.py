"""jellyfin collection actions journal

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-24 18:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "jellyfin_collection_actions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("scan_id", sa.Integer(), nullable=True),
        sa.Column("collection_id", sa.String(), nullable=False),
        sa.Column("collection_name", sa.String(), nullable=False),
        sa.Column("item_id", sa.String(), nullable=True),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("toolkit_version", sa.String(), nullable=False),
        sa.Column("ok", sa.Boolean(), nullable=False),
        sa.Column("error", sa.String(), nullable=True),
        sa.ForeignKeyConstraint(["scan_id"], ["scan_runs.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("jellyfin_collection_actions", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_jellyfin_collection_actions_collection_id"),
            ["collection_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_jellyfin_collection_actions_created_at"), ["created_at"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_jellyfin_collection_actions_item_id"), ["item_id"], unique=False
        )


def downgrade() -> None:
    with op.batch_alter_table("jellyfin_collection_actions", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_jellyfin_collection_actions_item_id"))
        batch_op.drop_index(batch_op.f("ix_jellyfin_collection_actions_created_at"))
        batch_op.drop_index(batch_op.f("ix_jellyfin_collection_actions_collection_id"))
    op.drop_table("jellyfin_collection_actions")
