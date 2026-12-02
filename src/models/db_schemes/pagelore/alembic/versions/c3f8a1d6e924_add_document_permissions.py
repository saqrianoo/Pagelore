"""Add document permissions: documents.acl, access groups, api_keys.user_id

Revision ID: c3f8a1d6e924
Revises: b81e4f0c7a52
Create Date: 2026-12-01 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'c3f8a1d6e924'
down_revision: Union[str, Sequence[str], None] = 'b81e4f0c7a52'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # Who may see a document (``user:<id>``, ``group:<name>``); NULL = public,
    # so every existing document stays visible as before.
    op.add_column('documents', sa.Column('acl', postgresql.ARRAY(sa.Text()), nullable=True))
    op.create_index('ix_documents_acl', 'documents', ['acl'], unique=False,
                    postgresql_using='gin')

    op.create_table(
        'access_groups',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('name', sa.String(length=128), nullable=False),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'),
                  nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'),
                  nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('name'),
    )
    op.create_table(
        'access_group_members',
        sa.Column('group_id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.String(length=256), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'),
                  nullable=False),
        sa.ForeignKeyConstraint(['group_id'], ['access_groups.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('group_id', 'user_id'),
    )
    op.create_index(op.f('ix_access_group_members_user_id'), 'access_group_members',
                    ['user_id'], unique=False)

    # A read key bound to one user (NULL = unbound).
    op.add_column('api_keys', sa.Column('user_id', sa.String(length=256), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('api_keys', 'user_id')
    op.drop_index(op.f('ix_access_group_members_user_id'), table_name='access_group_members')
    op.drop_table('access_group_members')
    op.drop_table('access_groups')
    op.drop_index('ix_documents_acl', table_name='documents', postgresql_using='gin')
    op.drop_column('documents', 'acl')
