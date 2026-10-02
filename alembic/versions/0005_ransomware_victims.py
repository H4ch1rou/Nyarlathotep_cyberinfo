"""Tabla ransomware_victims (sección Empresas vulneradas, datos de ransomware.live)

Revision ID: 0005
Revises: 0004
Create Date: 2026-10-01
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

import app.models.types

revision: str = "0005"
down_revision: Union[str, Sequence[str], None] = "0004"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "ransomware_victims",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("dedup_key", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=300), nullable=False),
        sa.Column("domain", sa.String(length=253), nullable=True),
        sa.Column("country_code", sa.String(length=2), nullable=True),
        sa.Column("country_name", sa.String(length=100), nullable=True),
        sa.Column("sector", sa.String(length=120), nullable=True),
        sa.Column("group_name", sa.String(length=120), nullable=False),
        sa.Column("published_at", app.models.types.UTCDateTime(timezone=True), nullable=False),
        sa.Column("attack_date", app.models.types.UTCDateTime(timezone=True), nullable=True),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("source_url", sa.String(length=1000), nullable=False),
        sa.Column("ingested_at", app.models.types.UTCDateTime(timezone=True), nullable=False),
        sa.Column("updated_at", app.models.types.UTCDateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("dedup_key"),
    )
    op.create_index("ix_rw_victims_country", "ransomware_victims", ["country_code"])
    op.create_index("ix_rw_victims_sector", "ransomware_victims", ["sector"])
    op.create_index("ix_rw_victims_group", "ransomware_victims", ["group_name"])
    op.create_index("ix_rw_victims_published", "ransomware_victims", ["published_at"])


def downgrade() -> None:
    op.drop_index("ix_rw_victims_published", table_name="ransomware_victims")
    op.drop_index("ix_rw_victims_group", table_name="ransomware_victims")
    op.drop_index("ix_rw_victims_sector", table_name="ransomware_victims")
    op.drop_index("ix_rw_victims_country", table_name="ransomware_victims")
    op.drop_table("ransomware_victims")
