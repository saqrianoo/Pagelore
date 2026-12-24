from .pagelore_base import SQLAlchemyBase
from sqlalchemy import BigInteger, Column, Float, ForeignKey, Integer, Text
from sqlalchemy.dialects.postgresql import BYTEA


class KeywordPosting(SQLAlchemyBase):
    """The compact keyword index: for one word (as ``chunks.search_vector``
    stores it) and one segment of a project (the chunks whose
    ``chunk_id >> 17`` is ``segment``), the chunks that hold it, packed as 4
    big-endian bytes each: ``(chunk_id & 0x1FFFF) << 8 | weight``. The weight
    (1-255) is BM25's term frequency part, with the chunk's length already
    counted in.

    Reading a common word this way takes milliseconds, where reading the
    chunks' tsvectors takes minutes in a large project. It is made from
    ``chunks.search_vector`` by ``KeywordIndexModel``, for the documents with
    ``keyword_merged``. A migration that changes ``search_vector`` must also
    empty both tables and set ``documents.keyword_merged`` to false."""

    __tablename__ = "keyword_postings"

    project_id = Column(Integer, ForeignKey("projects.project_id", ondelete="CASCADE"),
                        primary_key=True, autoincrement=False, nullable=False)
    # Byte order: faster, and independent of the database's locale.
    lexeme = Column(Text(collation="C"), primary_key=True, nullable=False)
    segment = Column(Integer, primary_key=True, autoincrement=False, nullable=False)
    chunk_count = Column(Integer, nullable=False)
    # STORAGE EXTERNAL (set by the migration): not compressed.
    data = Column(BYTEA, nullable=False)


class KeywordSegment(SQLAlchemyBase):
    """A segment of a project's compact keyword index: the chunks it covers
    and their documents (for permissions and document filters)."""

    __tablename__ = "keyword_segments"

    project_id = Column(Integer, ForeignKey("projects.project_id", ondelete="CASCADE"),
                        primary_key=True, autoincrement=False, nullable=False)
    segment = Column(Integer, primary_key=True, autoincrement=False, nullable=False)
    chunk_count = Column(Integer, nullable=False)
    # Sum of the chunks' lengths (distinct words), and the average chunk
    # length the segment's weights were computed with.
    total_length = Column(BigInteger, nullable=False)
    avg_length = Column(Float, nullable=False)
    # Per chunk, two 4-byte big-endian numbers: chunk_id & 0x1FFFF, document_id.
    documents = Column(BYTEA, nullable=False)
