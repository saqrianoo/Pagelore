"""Add parent chunks (small-to-big retrieval)

Revision ID: d4e8a17b5c63
Revises: c91f3a6d2e48
Create Date: 2026-11-27 21:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'd4e8a17b5c63'
down_revision: Union[str, Sequence[str], None] = 'c91f3a6d2e48'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table('parent_chunks',
    sa.Column('parent_id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('project_id', sa.Integer(), nullable=False),
    sa.Column('document_id', sa.Integer(), nullable=False),
    sa.Column('parent_index', sa.Integer(), nullable=False),
    sa.Column('parent_text', sa.Text(), nullable=False),
    sa.Column('parent_metadata', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['document_id'], ['documents.document_id'], name=op.f('fk_parent_chunks_document_id_documents'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['project_id'], ['projects.project_id'], name=op.f('fk_parent_chunks_project_id_projects'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('parent_id', name=op.f('pk_parent_chunks')),
    sa.UniqueConstraint('document_id', 'parent_index', name=op.f('uq_parent_chunks_document_id_parent_index'))
    )
    op.create_index(op.f('ix_parent_chunks_project_id'), 'parent_chunks', ['project_id'], unique=False)

    # Chunks indexed before this revision have no parent.
    op.add_column('chunks', sa.Column('parent_id', sa.BigInteger(), nullable=True))
    op.create_foreign_key(op.f('fk_chunks_parent_id_parent_chunks'), 'chunks', 'parent_chunks',
                          ['parent_id'], ['parent_id'], ondelete='CASCADE')
    op.create_index(op.f('ix_chunks_parent_id'), 'chunks', ['parent_id'], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f('ix_chunks_parent_id'), table_name='chunks')
    op.drop_constraint(op.f('fk_chunks_parent_id_parent_chunks'), 'chunks', type_='foreignkey')
    op.drop_column('chunks', 'parent_id')
    op.drop_index(op.f('ix_parent_chunks_project_id'), table_name='parent_chunks')
    op.drop_table('parent_chunks')
