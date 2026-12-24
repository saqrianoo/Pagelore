"""Runs background jobs from the Postgres queue in threads of this process.

- ``JOB_WORKERS`` threads claim queued jobs (``FOR UPDATE SKIP LOCKED``, so
  several processes can share the queue) and run them one at a time.
- One heartbeat thread refreshes the heartbeat of this process's running
  jobs (so a long document never looks dead), notices cancel requests,
  requeues jobs whose worker died (no heartbeat for ``JOB_STALE_SECONDS``)
  and, hourly, deletes old finished jobs and orphaned staging folders.
- One thread merges new chunks into the compact keyword index of large
  projects and, hourly, rebuilds its segments with many deleted chunks
  (``KeywordIndexModel``; one process at a time per project).
- ``stop`` lets each running job finish its current document, then puts
  the job back in the queue (that run does not count as an attempt). A
  document still running when ``stop`` gives up fails as the app closes its
  clients under it; the job then goes back in the queue too (or is requeued
  once its heartbeat is stale) rather than ending ``succeeded`` / ``failed``,
  and processes it again: a job skips only the documents it indexed.
- A worker whose job was requeued under it (its heartbeat came too late)
  writes nothing more: each write to a document's index holds the job
  (``current_job_hold``, ``JobModel.hold``), which then cannot be requeued
  until the write is over; a worker that no longer has it stops.

Tests use ``run_once`` / ``run_pending`` instead of threads.
"""
import logging
import os
import socket
import threading
import time
import uuid
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from typing import Callable, Dict, Iterator, List, Optional

from .JobController import JobController, JobFailed, JobRun, JobStopped
from .ProcessController import JobLostError
from models import JobModel, KeywordIndexModel, current_job_hold, current_job_id
from models.enums import JobKindEnum, JobStatusEnum
from utils import metrics, tracing

MAINTENANCE_SECONDS = 3600
# Between looks for documents to merge into the keyword index.
KEYWORD_INDEX_SECONDS = 15
# Jobs that add or change documents: when one finishes, a project with the
# graph's auto_build on gets a build of the new chunks queued.
INGESTION_KINDS = frozenset(kind.value for kind in JobKindEnum if kind != JobKindEnum.GRAPH)

LOST = "it was given to another worker (its heartbeat was late) or deleted with its " \
       "project; this worker stopped."


@dataclass
class _Run:
    job_id: int
    worker_id: str
    cancel: bool = False
    # The job was given to another worker (our heartbeat was too old).
    lost: bool = False


class JobWorker:

    def __init__(self, job_model: JobModel, make_controller: Callable[[], JobController],
                       settings, threads: Optional[int] = None,
                       keyword_index: Optional[KeywordIndexModel] = None):
        self.job_model = job_model
        self.keyword_index = keyword_index
        # A controller per job, made from the app's current clients.
        self.make_controller = make_controller
        self.threads = settings.JOB_WORKERS if threads is None else threads
        self.poll_seconds = max(0.1, float(settings.JOB_POLL_SECONDS))
        self.stale_seconds = max(1.0, float(settings.JOB_STALE_SECONDS))
        self.max_attempts = max(1, settings.JOB_MAX_ATTEMPTS)
        self.retention_days = settings.JOB_RETENTION_DAYS
        self.name = f"{socket.gethostname()}:{os.getpid()}"
        self.logger = logging.getLogger("pagelore.jobs")
        self._runs: Dict[int, _Run] = {}
        self._lock = threading.Lock()
        self._stopping = threading.Event()
        self._wake = threading.Event()
        self._threads: List[threading.Thread] = []
        self._last_maintenance: Optional[float] = None

    # ------------------------- lifecycle -------------------------

    def start(self) -> None:
        self._stopping.clear()
        for index in range(self.threads):
            thread = threading.Thread(target=self._work, name=f"pagelore-job-{index + 1}",
                                      daemon=True)
            thread.start()
            self._threads.append(thread)
        thread = threading.Thread(target=self._heartbeat, name="pagelore-job-heartbeat",
                                  daemon=True)
        thread.start()
        self._threads.append(thread)
        if self.keyword_index is not None and self.keyword_index.enabled:
            thread = threading.Thread(target=self._index_keywords,
                                      name="pagelore-keyword-index", daemon=True)
            thread.start()
            self._threads.append(thread)
        self.logger.info(f"Background jobs: {self.threads} worker thread(s) ({self.name})")

    def stop(self, timeout: float = 8.0) -> None:
        """Stop the threads; running jobs stop after their current document
        and go back to the queue. Waits up to ``timeout`` seconds: a document
        still processing then fails when the clients close, and is processed
        again when its job resumes."""
        if not self._threads:
            return
        self._stopping.set()
        self._wake.set()
        deadline = time.monotonic() + timeout
        for thread in self._threads:
            thread.join(max(0.0, deadline - time.monotonic()))
        busy = [t.name for t in self._threads if t.is_alive()]
        if busy:
            self.logger.warning(f"Background jobs still running at shutdown ({busy}); they "
                                f"are queued again after JOB_STALE_SECONDS "
                                f"({self.stale_seconds:g}s).")
        self._threads = []

    def wake(self) -> None:
        """A job was queued: look at the queue now."""
        self._wake.set()

    @property
    def running(self) -> List[int]:
        with self._lock:
            return list(self._runs)

    # ------------------------- for tests and tools -------------------------

    def run_once(self) -> Optional[int]:
        """Requeue dead jobs, then run the oldest queued job; its id, or None
        when the queue is empty."""
        self.recover()
        return self._run_next()

    def run_pending(self, limit: int = 100) -> List[int]:
        """Run queued jobs until none is left (at most ``limit``)."""
        done = []
        while len(done) < limit:
            job_id = self.run_once()
            if job_id is None:
                break
            done.append(job_id)
        return done

    # ------------------------- the loops -------------------------

    def _work(self) -> None:
        while not self._stopping.is_set():
            try:
                ran = self._run_next() is not None
            except Exception as error:  # the DB is unreachable, ...
                self.logger.error(f"Background jobs: {error}")
                ran = False
            if not ran:
                self._wake.wait(self.poll_seconds)
                self._wake.clear()

    def _heartbeat(self) -> None:
        interval = max(0.5, min(self.stale_seconds / 4, 30.0))
        while True:
            try:
                self.beat()
                self.recover()
                now = time.monotonic()
                if self._last_maintenance is None or \
                        now - self._last_maintenance >= MAINTENANCE_SECONDS:
                    self._last_maintenance = now
                    self.maintain()
            except Exception as error:
                self.logger.error(f"Background jobs heartbeat: {error}")
            if self._stopping.wait(interval):
                return

    def _index_keywords(self) -> None:
        cleaned: Optional[float] = None
        while True:
            try:
                self.keyword_index.merge_waiting(self._stopping.is_set)
                now = time.monotonic()
                if cleaned is None or now - cleaned >= MAINTENANCE_SECONDS:
                    cleaned = now
                    self.keyword_index.clean(self._stopping.is_set)
            except Exception as error:
                self.logger.error(f"Keyword index: {error}")
            if self._stopping.wait(KEYWORD_INDEX_SECONDS):
                return

    def beat(self) -> None:
        """Refresh our running jobs' heartbeats; note cancel requests and
        jobs we lost."""
        with self._lock:
            runs = list(self._runs.values())
        if not runs:
            return
        alive = self.job_model.heartbeat([(run.job_id, run.worker_id) for run in runs])
        for run in runs:
            if run.job_id not in alive:
                run.lost = True
            elif alive[run.job_id]:
                run.cancel = True

    def recover(self) -> list:
        """Requeue (or fail) jobs whose worker died; [(job_id, status)]."""
        recovered = self.job_model.recover_stale(self.stale_seconds, self.max_attempts)
        controller = None
        for job_id, status, payload in recovered:
            metrics.JOBS_RECOVERED.labels(status=status).inc()
            self.logger.warning(f"Job {job_id} had no heartbeat for {self.stale_seconds:g}s "
                                f"(its worker died): {status}.",
                                extra={"job_id": job_id, "job_status": status})
            if JobStatusEnum(status).finished:
                controller = controller or self.make_controller()
                controller.discard_files(job_id, payload)
        return [(job_id, status) for job_id, status, _ in recovered]

    def maintain(self) -> dict:
        deleted = self.job_model.delete_finished(self.retention_days)
        removed = self.make_controller().clean_staging()
        if deleted or removed:
            self.logger.info(f"Background jobs: deleted {deleted} finished job(s) older than "
                             f"{self.retention_days:g} days and {len(removed)} orphaned "
                             "staging folder(s).")
        return {"deleted_jobs": deleted, "removed_dirs": removed}

    # ------------------------- one job -------------------------

    def _should_stop(self, run: _Run) -> bool:
        return run.cancel or run.lost or self._stopping.is_set()

    @contextmanager
    def _hold(self, run: _Run) -> Iterator[bool]:
        """Whether the job is still ours (not requeued and given to another
        worker, nor deleted), and stays so while the block runs."""
        with self.job_model.hold(run.job_id, run.worker_id) as owned:
            if not owned:
                run.lost = True
            yield owned

    def _release_at_shutdown(self, run: _Run) -> bool:
        """A job that failed on a document while this worker was shutting
        down (``stop`` gave up and the clients closed under it: the
        document failed, or kept its index with the failure noted) goes
        back to the queue, to process that document again."""
        if not self._stopping.is_set() or run.cancel or run.lost:
            return False
        if not self.job_model.release(run.job_id, run.worker_id):
            return False
        self.logger.info(f"Job {run.job_id} broken by the shutdown; queued again.")
        return True

    def _report(self, run: _Run, progress: dict) -> None:
        cancel = self.job_model.set_progress(run.job_id, run.worker_id, progress)
        if cancel is None:
            run.lost = True
        elif cancel:
            run.cancel = True

    def _run_next(self) -> Optional[int]:
        worker_id = f"{self.name}:{uuid.uuid4().hex[:8]}"
        job = self.job_model.claim_next(worker_id)
        if job is None:
            return None
        run = _Run(job.job_id, worker_id, cancel=bool(job.cancel_requested))
        with self._lock:
            self._runs[job.job_id] = run
        token = current_job_id.set(job.job_id)
        hold_token = current_job_hold.set(lambda: self._hold(run))
        started = time.monotonic()
        fields = {"job_id": job.job_id, "job_kind": job.kind, "project_id": job.project_id,
                  "attempt": job.attempts}
        metrics.JOBS_STARTED.labels(kind=job.kind).inc()
        metrics.JOBS_RUNNING.labels(kind=job.kind).inc()
        if job.attempts == 1 and job.started_at is not None and job.created_at is not None:
            metrics.JOB_WAIT.labels(kind=job.kind).observe(
                max(0.0, (job.started_at - job.created_at).total_seconds()))
        # Each job run is a trace of its own (its documents, LLM calls, SQL).
        spans = ExitStack()
        current = spans.enter_context(tracing.span("job.run", {
            "job.id": job.job_id, "job.kind": job.kind, "job.project_id": job.project_id,
            "job.attempt": job.attempts}))
        self.logger.info(f"Job {job.job_id} ({job.kind}, project {job.project_id}) started "
                         f"(attempt {job.attempts})", extra=fields)
        controller: Optional[JobController] = None
        finished = False
        # succeeded, failed, cancelled, requeued (back in the queue) or lost
        # (given to another worker, or its outcome not stored).
        outcome = "lost"
        job_run = JobRun(job_id=job.job_id, project_id=job.project_id, kind=job.kind,
                         payload=job.payload or {}, attempts=job.attempts,
                         should_stop=lambda: self._should_stop(run),
                         report=lambda progress: self._report(run, progress),
                         progress=dict(job.progress or {}))
        try:
            controller = self.make_controller()
            if run.cancel:  # cancelled while running, then released by a shutdown
                raise JobStopped()
            result = controller.run(job_run)
            if job_run.broken and self._release_at_shutdown(run):
                outcome = "requeued"
            else:
                finished = self._finish(run, JobStatusEnum.SUCCEEDED, result=result)
                outcome = "succeeded" if finished else "lost"
        except JobStopped as stopped:
            if run.lost:
                self.logger.warning(f"Job {job.job_id}: {LOST}", extra=fields)
            elif run.cancel:
                finished = self._finish(run, JobStatusEnum.CANCELLED, result=stopped.result)
                outcome = "cancelled" if finished else "lost"
            elif self.job_model.release(job.job_id, worker_id):
                outcome = "requeued"
                self.logger.info(f"Job {job.job_id} stopped by the shutdown; queued again.",
                                 extra=fields)
        except Exception as error:
            tracing.mark_error(current, error)
            if run.lost or isinstance(error, JobLostError):
                self.logger.warning(f"Job {job.job_id}: {LOST}", extra=fields)
            elif controller is not None and self._release_at_shutdown(run):
                outcome = "requeued"
            else:
                message = controller.error_message(job.job_id, error) if controller else \
                    f"The job could not start ({type(error).__name__}); see the server logs."
                if controller is None:
                    self.logger.exception(f"Job {job.job_id} could not start: {error}",
                                          extra=fields)
                result = error.result if isinstance(error, JobFailed) else None
                finished = self._finish(run, JobStatusEnum.FAILED, result=result,
                                        error=message)
                outcome = "failed" if finished else "lost"
                fields["error_type"] = type(error).__name__
        finally:
            elapsed = time.monotonic() - started
            metrics.JOBS_RUNNING.labels(kind=job.kind).dec()
            metrics.JOBS_FINISHED.labels(kind=job.kind, status=outcome).inc()
            metrics.JOB_DURATION.labels(kind=job.kind).observe(elapsed,
                                                               exemplar=tracing.exemplar())
            tracing.set_attributes(current, {"job.status": outcome})
            current_job_hold.reset(hold_token)
            current_job_id.reset(token)
            try:
                with self._lock:
                    self._runs.pop(job.job_id, None)
                if finished and controller is not None:
                    controller.discard_files(job.job_id, job.payload)
                    if job.kind in INGESTION_KINDS:
                        controller.queue_auto_graph_build(job.project_id)
            finally:
                spans.close()
        level = logging.WARNING if outcome in ("failed", "lost") else logging.INFO
        self.logger.log(level, f"Job {job.job_id} ended ({outcome}) after {elapsed:.1f}s",
                        extra={**fields, "job_status": outcome,
                               "duration_ms": round(elapsed * 1000, 1)})
        return job.job_id

    def _finish(self, run: _Run, status: JobStatusEnum, result=None, error=None) -> bool:
        done = self.job_model.finish(run.job_id, run.worker_id, status, result=result,
                                     error=error)
        if not done:
            self.logger.warning(f"Job {run.job_id}: {LOST} Its outcome was not stored.",
                                extra={"job_id": run.job_id})
        return done
