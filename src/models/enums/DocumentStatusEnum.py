from enum import Enum


class DocumentStatusEnum(Enum):
    """``documents.status``: where a document is in the ingestion pipeline."""

    # Uploaded, not processed yet.
    PENDING = "pending"
    # Being loaded, chunked and embedded.
    PROCESSING = "processing"
    # Its chunks are in Postgres and the vector DB.
    INDEXED = "indexed"
    # Processing failed; ``documents.error`` says why.
    FAILED = "failed"
