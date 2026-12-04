"""Add the knowledge graph: projects.graph and the graph_* tables

Revision ID: d5e8b3a17f40
Revises: c3f8a1d6e924
Create Date: 2026-12-03 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'd5e8b3a17f40'
down_revision: Union[str, Sequence[str], None] = 'c3f8a1d6e924'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # The project's graph settings; NULL = no graph (every existing project).
    op.add_column('projects', sa.Column('graph', postgresql.JSONB(astext_type=sa.Text()),
                                        nullable=True))

    op.create_table(
        'graph_entities',
        sa.Column('entity_id', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('project_id', sa.Integer(), nullable=False),
        sa.Column('name', sa.String(length=256), nullable=False),
        sa.Column('normalized_name', sa.String(length=256), nullable=False),
        sa.Column('entity_type', sa.String(length=64), nullable=True),
        # The shorter names inside normalized_name: retrieval links name
        # variants ("colossus", "colossus computer") through them.
        sa.Column('name_runs', postgresql.ARRAY(sa.Text()), server_default='{}',
                  nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'),
                  nullable=False),
        sa.ForeignKeyConstraint(['project_id'], ['projects.project_id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('entity_id'),
        sa.UniqueConstraint('project_id', 'normalized_name', name='uq_graph_entities_name'),
    )
    op.create_index('ix_graph_entities_name_runs', 'graph_entities', ['name_runs'],
                    unique=False, postgresql_using='gin')
    op.create_table(
        'graph_mentions',
        sa.Column('entity_id', sa.BigInteger(), nullable=False),
        sa.Column('chunk_id', sa.BigInteger(), nullable=False),
        sa.Column('document_id', sa.Integer(), nullable=False),
        sa.Column('project_id', sa.Integer(), nullable=False),
        sa.Column('description', sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(['entity_id'], ['graph_entities.entity_id'],
                                ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['chunk_id'], ['chunks.chunk_id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('entity_id', 'chunk_id'),
    )
    op.create_index('ix_graph_mentions_chunk_id', 'graph_mentions', ['chunk_id'], unique=False)
    op.create_table(
        'graph_relations',
        sa.Column('relation_id', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('project_id', sa.Integer(), nullable=False),
        sa.Column('chunk_id', sa.BigInteger(), nullable=False),
        sa.Column('document_id', sa.Integer(), nullable=False),
        sa.Column('source_entity_id', sa.BigInteger(), nullable=False),
        sa.Column('target_entity_id', sa.BigInteger(), nullable=False),
        sa.Column('relation', sa.String(length=128), nullable=True),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('weight', sa.Float(), server_default='1', nullable=False),
        sa.ForeignKeyConstraint(['chunk_id'], ['chunks.chunk_id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['source_entity_id'], ['graph_entities.entity_id'],
                                ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['target_entity_id'], ['graph_entities.entity_id'],
                                ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('relation_id'),
    )
    op.create_index('ix_graph_relations_chunk_id', 'graph_relations', ['chunk_id'],
                    unique=False)
    op.create_index('ix_graph_relations_source', 'graph_relations', ['source_entity_id'],
                    unique=False)
    op.create_index('ix_graph_relations_target', 'graph_relations', ['target_entity_id'],
                    unique=False)
    op.create_table(
        'graph_chunks',
        sa.Column('chunk_id', sa.BigInteger(), nullable=False),
        sa.Column('project_id', sa.Integer(), nullable=False),
        sa.Column('document_id', sa.Integer(), nullable=False),
        sa.Column('extractor', sa.String(length=16), nullable=False),
        sa.Column('entity_count', sa.Integer(), server_default='0', nullable=False),
        sa.Column('relation_count', sa.Integer(), server_default='0', nullable=False),
        sa.Column('extracted_at', sa.DateTime(timezone=True), server_default=sa.text('now()'),
                  nullable=False),
        sa.ForeignKeyConstraint(['chunk_id'], ['chunks.chunk_id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('chunk_id'),
    )
    op.create_index(op.f('ix_graph_chunks_project_id'), 'graph_chunks', ['project_id'],
                    unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f('ix_graph_chunks_project_id'), table_name='graph_chunks')
    op.drop_table('graph_chunks')
    op.drop_index('ix_graph_relations_target', table_name='graph_relations')
    op.drop_index('ix_graph_relations_source', table_name='graph_relations')
    op.drop_index('ix_graph_relations_chunk_id', table_name='graph_relations')
    op.drop_table('graph_relations')
    op.drop_index('ix_graph_mentions_chunk_id', table_name='graph_mentions')
    op.drop_table('graph_mentions')
    # Its indexes (ix_graph_entities_name_runs) go with it.
    op.drop_table('graph_entities')
    op.drop_column('projects', 'graph')
