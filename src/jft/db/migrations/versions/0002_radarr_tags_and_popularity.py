"""radarr tags and popularity

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-03 15:34:18.872985
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("radarr_movies", schema=None) as batch_op:
        batch_op.add_column(sa.Column("tags", sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column("popularity", sa.Float(), nullable=True))
        batch_op.add_column(sa.Column("tmdb_votes", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("tmdb_rating", sa.Float(), nullable=True))
        batch_op.add_column(sa.Column("imdb_votes", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("imdb_rating", sa.Float(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("radarr_movies", schema=None) as batch_op:
        batch_op.drop_column("imdb_rating")
        batch_op.drop_column("imdb_votes")
        batch_op.drop_column("tmdb_rating")
        batch_op.drop_column("tmdb_votes")
        batch_op.drop_column("popularity")
        batch_op.drop_column("tags")
