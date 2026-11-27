"""Add full-text search: chunks.search_vector and projects.text_search_language

Revision ID: b7c41e2d9a05
Revises: 685150931b29
Create Date: 2026-11-27 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'b7c41e2d9a05'
down_revision: Union[str, Sequence[str], None] = '685150931b29'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('projects', sa.Column('text_search_language', sa.String(length=64),
                                        server_default='english', nullable=False))
    op.add_column('chunks', sa.Column('search_vector', postgresql.TSVECTOR(), nullable=True))

    # Index the chunks stored before this revision (before the GIN index is
    # built, which is faster than updating it row by row).
    op.execute("""
        UPDATE chunks AS c
        SET search_vector = to_tsvector(p.text_search_language::regconfig, c.chunk_text)
        FROM projects AS p
        WHERE p.project_id = c.project_id
    """)
    op.create_index('ix_chunks_search_vector', 'chunks', ['search_vector'], unique=False,
                    postgresql_using='gin')


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('ix_chunks_search_vector', table_name='chunks', postgresql_using='gin')
    op.drop_column('chunks', 'search_vector')
    op.drop_column('projects', 'text_search_language')
