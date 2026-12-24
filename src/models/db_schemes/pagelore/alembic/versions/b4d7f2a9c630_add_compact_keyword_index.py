"""Add the compact keyword index

Existing projects are searched as before until a job worker has merged their
documents into it (in the background, after the upgrade).

Revision ID: b4d7f2a9c630
Revises: a8f3c6e19d27
Create Date: 2026-12-24 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'b4d7f2a9c630'
down_revision: Union[str, Sequence[str], None] = 'a8f3c6e19d27'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'keyword_postings',
        sa.Column('project_id', sa.Integer(), autoincrement=False, nullable=False),
        sa.Column('lexeme', sa.Text(collation='C'), nullable=False),
        sa.Column('segment', sa.Integer(), autoincrement=False, nullable=False),
        sa.Column('chunk_count', sa.Integer(), nullable=False),
        sa.Column('data', postgresql.BYTEA(), nullable=False),
        sa.ForeignKeyConstraint(['project_id'], ['projects.project_id'],
                                name=op.f('fk_keyword_postings_project_id_projects'),
                                ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('project_id', 'lexeme', 'segment',
                                name=op.f('pk_keyword_postings')),
    )
    op.create_table(
        'keyword_segments',
        sa.Column('project_id', sa.Integer(), autoincrement=False, nullable=False),
        sa.Column('segment', sa.Integer(), autoincrement=False, nullable=False),
        sa.Column('chunk_count', sa.Integer(), nullable=False),
        sa.Column('total_length', sa.BigInteger(), nullable=False),
        sa.Column('avg_length', sa.Float(), nullable=False),
        sa.Column('documents', postgresql.BYTEA(), nullable=False),
        sa.ForeignKeyConstraint(['project_id'], ['projects.project_id'],
                                name=op.f('fk_keyword_segments_project_id_projects'),
                                ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('project_id', 'segment', name=op.f('pk_keyword_segments')),
    )
    # Packed numbers hardly compress; without trying, reads are faster.
    op.execute("ALTER TABLE keyword_postings ALTER COLUMN data SET STORAGE EXTERNAL")
    op.execute("ALTER TABLE keyword_segments ALTER COLUMN documents SET STORAGE EXTERNAL")

    op.add_column('documents', sa.Column('keyword_merged', sa.Boolean(),
                                         server_default=sa.text('false'), nullable=False))
    op.create_index('ix_documents_keyword_pending', 'documents', ['project_id'], unique=False,
                    postgresql_where=sa.text("NOT keyword_merged AND status = 'indexed'"))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('ix_documents_keyword_pending', table_name='documents')
    op.drop_column('documents', 'keyword_merged')
    op.drop_table('keyword_segments')
    op.drop_table('keyword_postings')
