"""Add documents.previous_status

Revision ID: b81e4f0c7a52
Revises: a3d9e6c27f14
Create Date: 2026-11-30 22:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b81e4f0c7a52'
down_revision: Union[str, Sequence[str], None] = 'a3d9e6c27f14'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # The status a document had when it was last claimed for processing: a
    # job interrupted by a restart puts it back (an indexed one stays indexed).
    op.add_column('documents', sa.Column('previous_status', sa.String(length=16),
                                         nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('documents', 'previous_status')
