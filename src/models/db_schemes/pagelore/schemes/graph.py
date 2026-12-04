from .pagelore_base import SQLAlchemyBase
from sqlalchemy import (BigInteger, Column, DateTime, Float, ForeignKey, Index, Integer, String,
                        Text, UniqueConstraint, func)
from sqlalchemy.dialects.postgresql import ARRAY

# The knowledge graph of a project: entities found in its chunks, which
# chunks mention them, and the relations between them that a chunk states.
# Every mention and relation belongs to a chunk (ON DELETE CASCADE), so
# re-processing or deleting a document removes what was extracted from it;
# entities no chunk mentions any more are deleted after each build.


class GraphEntity(SQLAlchemyBase):
    """An entity (a person, an organization, a term, ...), one per
    normalized name in a project: the same name found in several chunks or
    documents is one entity."""

    __tablename__ = "graph_entities"

    entity_id = Column(BigInteger, primary_key=True, autoincrement=True, nullable=False)
    project_id = Column(Integer, ForeignKey("projects.project_id", ondelete="CASCADE"),
                        nullable=False)
    # As first found; ``normalized_name`` is what makes it one entity.
    name = Column(String(256), nullable=False)
    normalized_name = Column(String(256), nullable=False)
    entity_type = Column(String(64), nullable=True)
    # The shorter names inside ``normalized_name`` (its runs of 1 to 6
    # words, the whole name excepted): links "Colossus computer" to
    # "Colossus" as a variant of one name.
    name_runs = Column(ARRAY(Text), nullable=False, server_default="{}")
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint("project_id", "normalized_name", name="uq_graph_entities_name"),
        Index("ix_graph_entities_name_runs", name_runs, postgresql_using="gin"),
    )


class GraphMention(SQLAlchemyBase):
    """A chunk mentions an entity; ``description`` is what that chunk says
    about it (LLM extractor), shown only to callers who may see the chunk."""

    __tablename__ = "graph_mentions"

    entity_id = Column(BigInteger, ForeignKey("graph_entities.entity_id", ondelete="CASCADE"),
                       primary_key=True, nullable=False)
    chunk_id = Column(BigInteger, ForeignKey("chunks.chunk_id", ondelete="CASCADE"),
                      primary_key=True, nullable=False)
    document_id = Column(Integer, nullable=False)
    project_id = Column(Integer, nullable=False)
    description = Column(Text, nullable=True)

    __table_args__ = (
        Index("ix_graph_mentions_chunk_id", "chunk_id"),
    )


class GraphRelation(SQLAlchemyBase):
    """A relation between two entities that one chunk states."""

    __tablename__ = "graph_relations"

    relation_id = Column(BigInteger, primary_key=True, autoincrement=True, nullable=False)
    project_id = Column(Integer, nullable=False)
    chunk_id = Column(BigInteger, ForeignKey("chunks.chunk_id", ondelete="CASCADE"),
                      nullable=False)
    document_id = Column(Integer, nullable=False)
    source_entity_id = Column(BigInteger,
                              ForeignKey("graph_entities.entity_id", ondelete="CASCADE"),
                              nullable=False)
    target_entity_id = Column(BigInteger,
                              ForeignKey("graph_entities.entity_id", ondelete="CASCADE"),
                              nullable=False)
    # A short label ("acquired", "located in"); null for co-occurrence.
    relation = Column(String(128), nullable=True)
    description = Column(Text, nullable=True)
    weight = Column(Float, nullable=False, server_default="1")

    __table_args__ = (
        Index("ix_graph_relations_chunk_id", "chunk_id"),
        Index("ix_graph_relations_source", "source_entity_id"),
        Index("ix_graph_relations_target", "target_entity_id"),
    )


class GraphChunk(SQLAlchemyBase):
    """A chunk the graph was extracted from (whether or not it had any
    entity): a build skips these."""

    __tablename__ = "graph_chunks"

    chunk_id = Column(BigInteger, ForeignKey("chunks.chunk_id", ondelete="CASCADE"),
                      primary_key=True, nullable=False)
    project_id = Column(Integer, nullable=False, index=True)
    document_id = Column(Integer, nullable=False)
    extractor = Column(String(16), nullable=False)
    entity_count = Column(Integer, nullable=False, server_default="0")
    relation_count = Column(Integer, nullable=False, server_default="0")
    extracted_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
