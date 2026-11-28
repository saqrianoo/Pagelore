"""Add chunk context (contextual retrieval)

Revision ID: e5a2c94f1b37
Revises: d4e8a17b5c63
Create Date: 2026-11-28 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'e5a2c94f1b37'
down_revision: Union[str, Sequence[str], None] = 'd4e8a17b5c63'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # The LLM-written context of each chunk (llm_context). Chunks indexed
    # before this revision have none, and their search_vector (built from
    # chunk_text alone) stays valid.
    op.add_column('chunks', sa.Column('chunk_context', sa.Text(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    # The search_vector of chunks with a context still holds its words;
    # rebuild it from chunk_text alone.
    op.execute(
        "UPDATE chunks AS c SET search_vector = to_tsvector(p.text_search_language::regconfig, "
        "c.chunk_text) FROM projects AS p "
        "WHERE p.project_id = c.project_id AND c.chunk_context IS NOT NULL")
    op.drop_column('chunks', 'chunk_context')
