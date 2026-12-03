from enum import Enum


class JobStatusEnum(str, Enum):
    """``jobs.status``: where a background job is."""

    # Waiting for a worker.
    QUEUED = "queued"
    # A worker is running it.
    RUNNING = "running"
    # Finished; its documents have their own status (indexed / failed).
    SUCCEEDED = "succeeded"
    # The job itself failed (the source, the project gone, interrupted too often).
    FAILED = "failed"
    # Cancelled; the work done before is kept.
    CANCELLED = "cancelled"

    @property
    def finished(self) -> bool:
        return self in (JobStatusEnum.SUCCEEDED, JobStatusEnum.FAILED, JobStatusEnum.CANCELLED)


class JobKindEnum(str, Enum):
    """``jobs.kind``: what a background job does."""

    # Process uploaded files or text items (already stored by the request).
    UPLOAD = "upload"
    TEXT = "text"
    # Fetch, store and process web pages / S3 objects.
    URL = "url"
    S3 = "s3"
    # Re-read the project's web and S3 documents.
    SYNC = "sync"
    # Re-index the project's documents.
    REINDEX = "reindex"
    # Re-process one document.
    PROCESS = "process"
    # Extract the knowledge graph of the chunks not yet extracted.
    GRAPH = "graph"
