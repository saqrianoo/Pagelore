from .pagelore_base import SQLAlchemyBase
from sqlalchemy import (Boolean, Column, DateTime, ForeignKey, Index, Integer, String, Text,
                        func, text)
from sqlalchemy.dialects.postgresql import JSONB


class Job(SQLAlchemyBase):
    """A background job (``background: true``): an import, a sync, a
    re-index or a document to re-process. Workers claim queued jobs with
    ``FOR UPDATE SKIP LOCKED``, so each runs once even with several
    replicas; a running job whose heartbeat stops (the process died) is
    queued again, up to JOB_MAX_ATTEMPTS."""

    __tablename__ = "jobs"

    job_id = Column(Integer, primary_key=True, autoincrement=True, nullable=False)
    project_id = Column(Integer, ForeignKey("projects.project_id", ondelete="CASCADE"),
                        nullable=False)

    # JobKindEnum and JobStatusEnum values.
    kind = Column(String(16), nullable=False)
    status = Column(String(16), nullable=False, server_default="queued")
    # What the job needs to run, or run again: the request's options, the
    # documents, the staging folder of uploaded files.
    payload = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    # {"stage": ..., "total": n, "done": k, "counts": {status: n}}
    progress = Column(JSONB, nullable=True)
    # What an inline request returns: results, counts, stats, warnings.
    result = Column(JSONB, nullable=True)
    error = Column(Text, nullable=True)

    # Runs started (a run interrupted by a restart counts).
    attempts = Column(Integer, nullable=False, server_default="0")
    cancel_requested = Column(Boolean, nullable=False, server_default="false")
    # The worker running it (host:pid:random); writes from a worker that
    # lost the job (its heartbeat was too old) are ignored.
    worker_id = Column(String(128), nullable=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    started_at = Column(DateTime(timezone=True), nullable=True)
    heartbeat_at = Column(DateTime(timezone=True), nullable=True)
    finished_at = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        # Workers look for queued (and stale running) jobs, oldest first.
        Index("ix_jobs_status_job_id", status, job_id),
        Index("ix_jobs_project_id_job_id", project_id, job_id),
    )

    def to_dict(self, with_result: bool = True) -> dict:
        data = {
            "job_id": self.job_id,
            "project_id": self.project_id,
            "kind": self.kind,
            "status": self.status,
            "progress": self.progress,
            "error": self.error,
            "attempts": self.attempts,
            "cancel_requested": self.cancel_requested,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
        }
        if with_result:
            data["result"] = self.result
        return data
