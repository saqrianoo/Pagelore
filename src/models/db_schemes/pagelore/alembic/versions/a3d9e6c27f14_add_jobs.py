"""Add background jobs

Revision ID: a3d9e6c27f14
Revises: f7c2b9d41a86
Create Date: 2026-11-29 20:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'a3d9e6c27f14'
down_revision: Union[str, Sequence[str], None] = 'f7c2b9d41a86'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'jobs',
        sa.Column('job_id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('project_id', sa.Integer(), nullable=False),
        sa.Column('kind', sa.String(length=16), nullable=False),
        sa.Column('status', sa.String(length=16), server_default='queued', nullable=False),
        sa.Column('payload', postgresql.JSONB(astext_type=sa.Text()),
                  server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column('progress', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column('result', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column('error', sa.Text(), nullable=True),
        sa.Column('attempts', sa.Integer(), server_default='0', nullable=False),
        sa.Column('cancel_requested', sa.Boolean(), server_default='false', nullable=False),
        sa.Column('worker_id', sa.String(length=128), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'),
                  nullable=False),
        sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('heartbeat_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['project_id'], ['projects.project_id'],
                                name=op.f('fk_jobs_project_id_projects'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('job_id', name=op.f('pk_jobs')),
    )
    op.create_index('ix_jobs_status_job_id', 'jobs', ['status', 'job_id'], unique=False)
    op.create_index('ix_jobs_project_id_job_id', 'jobs', ['project_id', 'job_id'], unique=False)

    op.add_column('documents', sa.Column('job_id', sa.Integer(), nullable=True))
    op.create_index(op.f('ix_documents_job_id'), 'documents', ['job_id'], unique=False)
    op.create_foreign_key(op.f('fk_documents_job_id_jobs'), 'documents', 'jobs', ['job_id'],
                          ['job_id'], ondelete='SET NULL')


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint(op.f('fk_documents_job_id_jobs'), 'documents', type_='foreignkey')
    op.drop_index(op.f('ix_documents_job_id'), table_name='documents')
    op.drop_column('documents', 'job_id')
    op.drop_index('ix_jobs_project_id_job_id', table_name='jobs')
    op.drop_index('ix_jobs_status_job_id', table_name='jobs')
    op.drop_table('jobs')
