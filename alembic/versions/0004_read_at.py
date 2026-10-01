"""Fecha de lectura por usuario (user_article_state.read_at)

Revision ID: 0004
Revises: 0003
Create Date: 2026-10-01

Los artículos ya marcados como leídos toman updated_at como fecha de lectura aproximada.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

import app.models.types

revision: str = "0004"
down_revision: Union[str, Sequence[str], None] = "0003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("user_article_state") as batch_op:
        batch_op.add_column(
            sa.Column("read_at", app.models.types.UTCDateTime(timezone=True), nullable=True)
        )
        batch_op.create_index("ix_user_article_state_read_at", ["read_at"])
    op.execute("UPDATE user_article_state SET read_at = updated_at WHERE is_read")


def downgrade() -> None:
    with op.batch_alter_table("user_article_state") as batch_op:
        batch_op.drop_index("ix_user_article_state_read_at")
        batch_op.drop_column("read_at")
