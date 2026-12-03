from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

JobStatus = Literal["queued", "running", "succeeded", "failed", "cancelled"]
JobKind = Literal["upload", "text", "url", "s3", "sync", "reindex", "process", "graph"]


class JobSummary(BaseModel):
    job_id: int
    project_id: int
    kind: JobKind = Field(description="What it does: upload | text | url | s3 | sync | "
                                      "reindex | process | graph.")
    status: JobStatus = Field(description="queued | running | succeeded | failed | "
                                          "cancelled (the last three are final).")
    progress: Optional[Dict[str, Any]] = Field(
        None, description="While it runs: stage, total, done, indexed, failed.")
    error: Optional[str] = Field(None, description="Why it failed.")
    attempts: int = Field(description="Runs started; a run interrupted by a restart is "
                                      "retried up to JOB_MAX_ATTEMPTS times.")
    cancel_requested: bool
    created_at: datetime
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None


class JobResponse(JobSummary):
    result: Optional[Dict[str, Any]] = Field(
        None, description="When it ends: counts, per-item results, stats and warnings, like "
                          "the matching inline response (partial if cancelled).")


class JobListResponse(BaseModel):
    jobs: List[JobSummary] = Field(description="Newest first, without their result.")
    total: int
    page: int
    page_size: int
