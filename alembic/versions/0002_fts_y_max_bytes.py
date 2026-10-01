"""FTS5 sobre título y resumen de artículos (solo SQLite) y sources.max_bytes

Revision ID: 0002
Revises: 0001
Create Date: 2026-10-01

En PostgreSQL esta migración no hace nada: la búsqueda cae a ILIKE (ver app/search.py) y
puede sustituirse por un índice tsvector/GIN en una migración específica.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: Union[str, Sequence[str], None] = "0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("sources") as batch_op:
        batch_op.add_column(sa.Column("max_bytes", sa.Integer(), nullable=True))
    if op.get_bind().dialect.name != "sqlite":
        return
    op.execute(
        """
        CREATE VIRTUAL TABLE article_fts USING fts5(
            title, summary,
            content='articles', content_rowid='id',
            tokenize='unicode61 remove_diacritics 2'
        )
        """
    )
    op.execute(
        """
        CREATE TRIGGER articles_fts_ai AFTER INSERT ON articles BEGIN
            INSERT INTO article_fts(rowid, title, summary)
            VALUES (new.id, new.title, new.summary);
        END
        """
    )
    op.execute(
        """
        CREATE TRIGGER articles_fts_ad AFTER DELETE ON articles BEGIN
            INSERT INTO article_fts(article_fts, rowid, title, summary)
            VALUES ('delete', old.id, old.title, old.summary);
        END
        """
    )
    op.execute(
        """
        CREATE TRIGGER articles_fts_au AFTER UPDATE OF title, summary ON articles BEGIN
            INSERT INTO article_fts(article_fts, rowid, title, summary)
            VALUES ('delete', old.id, old.title, old.summary);
            INSERT INTO article_fts(rowid, title, summary)
            VALUES (new.id, new.title, new.summary);
        END
        """
    )
    op.execute("INSERT INTO article_fts(article_fts) VALUES ('rebuild')")


def downgrade() -> None:
    if op.get_bind().dialect.name == "sqlite":
        op.execute("DROP TRIGGER IF EXISTS articles_fts_au")
        op.execute("DROP TRIGGER IF EXISTS articles_fts_ad")
        op.execute("DROP TRIGGER IF EXISTS articles_fts_ai")
        op.execute("DROP TABLE IF EXISTS article_fts")
    with op.batch_alter_table("sources") as batch_op:
        batch_op.drop_column("max_bytes")
