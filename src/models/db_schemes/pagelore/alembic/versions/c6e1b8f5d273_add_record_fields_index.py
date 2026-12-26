"""Add the index of the typed fields of emails, chats and tickets

Metadata filters read them from documents.document_metadata. Only documents
that have them are in the index.

Revision ID: c6e1b8f5d273
Revises: b4d7f2a9c630
Create Date: 2026-12-25 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'c6e1b8f5d273'
down_revision: Union[str, Sequence[str], None] = 'b4d7f2a9c630'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_index('ix_documents_record_fields', 'documents', ['document_metadata'],
                    unique=False, postgresql_using='gin',
                    postgresql_ops={'document_metadata': 'jsonb_path_ops'},
                    postgresql_where=sa.text("document_metadata ? 'record_type'"))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('ix_documents_record_fields', table_name='documents')
