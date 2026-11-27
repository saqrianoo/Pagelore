"""Add document sources, user metadata and versions

Revision ID: c91f3a6d2e48
Revises: b7c41e2d9a05
Create Date: 2026-11-27 18:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'c91f3a6d2e48'
down_revision: Union[str, Sequence[str], None] = 'b7c41e2d9a05'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('documents', sa.Column('user_metadata', postgresql.JSONB(astext_type=sa.Text()),
                                         server_default=sa.text("'{}'::jsonb"), nullable=False))
    op.add_column('documents', sa.Column('source', sa.String(length=16),
                                         server_default='upload', nullable=False))
    op.add_column('documents', sa.Column('source_uri', sa.Text(), nullable=True))
    op.add_column('documents', sa.Column('source_info', postgresql.JSONB(astext_type=sa.Text()),
                                         nullable=True))
    op.add_column('documents', sa.Column('external_id', sa.String(length=2048), nullable=True))
    op.add_column('documents', sa.Column('version', sa.Integer(), server_default='1',
                                         nullable=False))

    # Documents uploaded before this revision are keyed by their file name,
    # as new uploads are.
    op.execute("UPDATE documents SET external_id = file_name")

    op.create_index('ix_documents_project_id_external_id', 'documents',
                    ['project_id', sa.text('md5(external_id)')], unique=False)
    op.create_index('ix_documents_user_metadata', 'documents', ['user_metadata'], unique=False,
                    postgresql_using='gin')


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('ix_documents_user_metadata', table_name='documents', postgresql_using='gin')
    op.drop_index('ix_documents_project_id_external_id', table_name='documents')
    op.drop_column('documents', 'version')
    op.drop_column('documents', 'external_id')
    op.drop_column('documents', 'source_info')
    op.drop_column('documents', 'source_uri')
    op.drop_column('documents', 'source')
    op.drop_column('documents', 'user_metadata')
