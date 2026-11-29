from contextvars import ContextVar
from datetime import timedelta
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from sqlalchemy import delete, func, select, tuple_, update
from sqlalchemy.orm import defer

from .BaseDataModel import BaseDataModel
from .db_schemes import Document, Job
from .enums import DocumentStatusEnum, JobKindEnum, JobStatusEnum

# The job the current thread is running (set by the worker), so a document
# claimed for processing records it: a job interrupted by a restart then
# finds the documents it left ``processing``.
current_job_id: ContextVar[Optional[int]] = ContextVar("current_job_id", default=None)

FINISHED = [JobStatusEnum.SUCCEEDED.value, JobStatusEnum.FAILED.value,
            JobStatusEnum.CANCELLED.value]


class JobModel(BaseDataModel):
    """Background jobs: a queue in Postgres. Synchronous; workers call it
    from their threads, routes from the threadpool.

    A worker claims a job (``claim_next``) under a ``worker_id`` it makes
    for that run; every later write by the worker names it, so a worker
    that lost its job (its heartbeat was too old and the job was given to
    another) changes nothing."""

    def __init__(self, db_client: object):
        super().__init__(db_client=db_client)
        self.db_client = db_client

    @classmethod
    def create_instance(cls, db_client: object):
        instance = cls(db_client)
        return instance

    # ------------------------- the API -------------------------

    def create_job(self, project_id: int, kind: JobKindEnum,
                   payload: Dict[str, Any]) -> Job:
        with self.db_client() as session:
            with session.begin():
                job = Job(project_id=project_id, kind=JobKindEnum(kind).value,
                          status=JobStatusEnum.QUEUED.value, payload=self.strip_nul(payload))
                session.add(job)
            session.refresh(job)
        return job

    def get_job(self, project_id: int, job_id: int) -> Optional[Job]:
        with self.db_client() as session:
            return session.execute(
                select(Job).where(Job.project_id == project_id, Job.job_id == job_id)
            ).scalar_one_or_none()

    def list_jobs(self, project_id: int, status: Optional[str] = None,
                  kind: Optional[str] = None, page: int = 1,
                  page_size: int = 50) -> Tuple[List[Job], int]:
        """One page of the project's jobs, newest first (without their
        payload and result), and the total count."""
        conditions = [Job.project_id == project_id]
        if status:
            conditions.append(Job.status == status)
        if kind:
            conditions.append(Job.kind == kind)
        with self.db_client() as session:
            total = session.execute(
                select(func.count()).select_from(Job).where(*conditions)).scalar_one()
            jobs = session.execute(
                select(Job).where(*conditions).options(defer(Job.payload), defer(Job.result))
                .order_by(Job.job_id.desc()).offset((page - 1) * page_size).limit(page_size)
            ).scalars().all()
        return list(jobs), total

    def request_cancel(self, project_id: int, job_id: int) -> Optional[Job]:
        """A queued job is cancelled at once; a running one is asked to stop
        (its worker stops between documents). None if there is no such job."""
        with self.db_client() as session:
            with session.begin():
                job = session.execute(
                    select(Job).where(Job.project_id == project_id, Job.job_id == job_id)
                    .with_for_update()
                ).scalar_one_or_none()
                if job is None:
                    return None
                if job.status == JobStatusEnum.QUEUED.value:
                    job.status = JobStatusEnum.CANCELLED.value
                    job.finished_at = func.now()
                    job.cancel_requested = True
                elif job.status == JobStatusEnum.RUNNING.value:
                    job.cancel_requested = True
            session.refresh(job)
        return job

    # ------------------------- workers -------------------------

    def claim_next(self, worker_id: str) -> Optional[Job]:
        """The oldest queued job, now ``running`` under ``worker_id``; None
        when the queue is empty. Concurrent workers skip each other's row."""
        with self.db_client() as session:
            with session.begin():
                job = session.execute(
                    select(Job).where(Job.status == JobStatusEnum.QUEUED.value)
                    .order_by(Job.job_id).limit(1).with_for_update(skip_locked=True)
                ).scalar_one_or_none()
                if job is None:
                    return None
                job.status = JobStatusEnum.RUNNING.value
                job.worker_id = worker_id
                job.attempts = Job.attempts + 1
                job.started_at = func.coalesce(Job.started_at, func.now())
                job.heartbeat_at = func.now()
            session.refresh(job)
        return job

    def heartbeat(self, runs: Iterable[Tuple[int, str]]) -> Dict[int, bool]:
        """Refresh the heartbeat of running jobs, given as (job_id,
        worker_id); returns {job_id: cancel_requested} for those the worker
        still has."""
        runs = list(runs)
        if not runs:
            return {}
        with self.db_client() as session:
            with session.begin():
                rows = session.execute(
                    update(Job)
                    .where(tuple_(Job.job_id, Job.worker_id).in_(runs),
                           Job.status == JobStatusEnum.RUNNING.value)
                    .values(heartbeat_at=func.now())
                    .returning(Job.job_id, Job.cancel_requested)
                ).all()
        return {job_id: cancel for job_id, cancel in rows}

    def set_progress(self, job_id: int, worker_id: str,
                     progress: Dict[str, Any]) -> Optional[bool]:
        """Store the progress (and refresh the heartbeat); returns whether
        the job was asked to stop, or None if the worker lost it."""
        with self.db_client() as session:
            with session.begin():
                row = session.execute(
                    update(Job)
                    .where(Job.job_id == job_id, Job.worker_id == worker_id,
                           Job.status == JobStatusEnum.RUNNING.value)
                    .values(progress=self.strip_nul(progress), heartbeat_at=func.now())
                    .returning(Job.cancel_requested)
                ).first()
        return None if row is None else row[0]

    def finish(self, job_id: int, worker_id: str, status: JobStatusEnum,
               result: Optional[Dict[str, Any]] = None, error: Optional[str] = None,
               progress: Optional[Dict[str, Any]] = None) -> bool:
        values: Dict[str, Any] = {"status": JobStatusEnum(status).value,
                                  "result": self.strip_nul(result), "error": error,
                                  "finished_at": func.now()}
        if progress is not None:
            values["progress"] = self.strip_nul(progress)
        with self.db_client() as session:
            with session.begin():
                done = session.execute(
                    update(Job)
                    .where(Job.job_id == job_id, Job.worker_id == worker_id,
                           Job.status == JobStatusEnum.RUNNING.value)
                    .values(**values)
                ).rowcount
                if done:
                    # Documents it claimed and did not finish (a crash in
                    # between, or an error outside ``process``).
                    self._reset_documents(session, job_id, DocumentStatusEnum.FAILED,
                                          f"Job {job_id} stopped before this document "
                                          "was processed.")
        return bool(done)

    def release(self, job_id: int, worker_id: str) -> bool:
        """Put a running job back in the queue (the worker is shutting
        down); this run does not count as an attempt."""
        with self.db_client() as session:
            with session.begin():
                done = session.execute(
                    update(Job)
                    .where(Job.job_id == job_id, Job.worker_id == worker_id,
                           Job.status == JobStatusEnum.RUNNING.value)
                    .values(status=JobStatusEnum.QUEUED.value, worker_id=None,
                            attempts=func.greatest(Job.attempts - 1, 0))
                ).rowcount
                if done:
                    self._reset_documents(session, job_id, DocumentStatusEnum.PENDING)
        return bool(done)

    def recover_stale(self, stale_seconds: float,
                      max_attempts: int) -> List[Tuple[int, str, Optional[dict]]]:
        """Running jobs whose heartbeat is older than ``stale_seconds`` (their
        process died): queued again, or failed after ``max_attempts`` runs.
        The documents they left ``processing`` go back to ``pending`` (or
        ``failed``). Returns (job_id, new status, payload) for each."""
        recovered = []
        with self.db_client() as session:
            with session.begin():
                jobs = session.execute(
                    select(Job).where(
                        Job.status == JobStatusEnum.RUNNING.value,
                        Job.heartbeat_at < func.now() - timedelta(seconds=stale_seconds))
                    .order_by(Job.job_id).with_for_update(skip_locked=True)
                ).scalars().all()
                for job in jobs:
                    job.worker_id = None
                    if job.attempts >= max_attempts or job.cancel_requested:
                        job.status = (JobStatusEnum.CANCELLED if job.cancel_requested
                                      else JobStatusEnum.FAILED).value
                        job.finished_at = func.now()
                        if not job.cancel_requested:
                            job.error = (f"Interrupted {job.attempts} time(s) (the server "
                                         "restarted or the worker stopped responding); "
                                         "not retried (JOB_MAX_ATTEMPTS).")
                        self._reset_documents(session, job.job_id, DocumentStatusEnum.FAILED,
                                              f"Job {job.job_id} was interrupted while "
                                              "processing this document.")
                    else:
                        job.status = JobStatusEnum.QUEUED.value
                        self._reset_documents(session, job.job_id, DocumentStatusEnum.PENDING)
                    recovered.append((job.job_id, job.status, job.payload))
        return recovered

    def delete_finished(self, older_than_days: float) -> int:
        with self.db_client() as session:
            with session.begin():
                return session.execute(
                    delete(Job).where(
                        Job.status.in_(FINISHED),
                        Job.finished_at < func.now() - timedelta(days=older_than_days))
                ).rowcount

    def unfinished_staging_dirs(self) -> Set[str]:
        """The staging folders queued and running jobs still need: the
        upload's ``work_dir`` and the run folder ``job-<id>``."""
        with self.db_client() as session:
            rows = session.execute(
                select(Job.job_id, Job.payload["work_dir"].astext).where(
                    Job.status.in_([JobStatusEnum.QUEUED.value, JobStatusEnum.RUNNING.value]))
            ).all()
        names = {f"job-{job_id}" for job_id, _ in rows}
        return names | {work_dir for _, work_dir in rows if work_dir}

    @staticmethod
    def _reset_documents(session, job_id: int, status: DocumentStatusEnum,
                         error: Optional[str] = None) -> None:
        session.execute(
            update(Document)
            .where(Document.job_id == job_id,
                   Document.status == DocumentStatusEnum.PROCESSING.value)
            .values(status=status.value, error=error)
        )
