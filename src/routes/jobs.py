"""Background jobs: imports, uploads and re-indexing started with
``background=true`` run as jobs; clients poll them here."""
from typing import Annotated, Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from starlette.concurrency import run_in_threadpool

from controllers import JobController
from models import JobModel, ProjectModel
from .auth import Authorize, deny_user_keys
from .dependencies import get_job_controller, get_job_model, get_project_model
from .schemas.jobs import JobKind, JobListResponse, JobResponse, JobStatus

jobs_router = APIRouter(
    prefix="/api/v1/projects",
    tags=["api_v1", "jobs"],
    dependencies=[Depends(Authorize()), Depends(deny_user_keys)],
)

Jobs = Annotated[JobController, Depends(get_job_controller)]
# Reading jobs (polled often) needs only the tables, not the controllers.
JobTable = Annotated[JobModel, Depends(get_job_model)]
ProjectTable = Annotated[ProjectModel, Depends(get_project_model)]
ProjectId = Annotated[int, Path(ge=1)]
JobId = Annotated[int, Path(ge=1)]

JOB_NOT_FOUND = {404: {"description": "Project or job not found."}}


def _not_found(project_id: int, job_id: int) -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                         detail=f"Job {job_id} not found in project {project_id}.")


@jobs_router.get("/{project_id}/jobs", response_model=JobListResponse,
                 responses={404: {"description": "Project not found."}})
async def list_jobs(project_id: ProjectId, jobs: JobTable, projects: ProjectTable,
                    status_: Annotated[Optional[JobStatus], Query(alias="status")] = None,
                    kind: Optional[JobKind] = None,
                    page: Annotated[int, Query(ge=1)] = 1,
                    page_size: Annotated[int, Query(ge=1, le=200)] = 50):
    """The project's jobs, newest first. Finished jobs are kept for
    JOB_RETENTION_DAYS."""
    if await run_in_threadpool(projects.get_project, project_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail=f"Project {project_id} not found.")
    items, total = await run_in_threadpool(jobs.list_jobs, project_id, status_, kind,
                                           page, page_size)
    return {"jobs": [job.to_dict(with_result=False) for job in items], "total": total,
            "page": page, "page_size": page_size}


@jobs_router.get("/{project_id}/jobs/{job_id}", response_model=JobResponse,
                 responses=JOB_NOT_FOUND)
async def get_job(project_id: ProjectId, job_id: JobId, jobs: JobTable):
    """A job: its status, progress while it runs, and its result or error
    when it ends."""
    job = await run_in_threadpool(jobs.get_job, project_id, job_id)
    if job is None:
        raise _not_found(project_id, job_id)
    return job.to_dict()


@jobs_router.post("/{project_id}/jobs/{job_id}/cancel", response_model=JobResponse,
                  responses=JOB_NOT_FOUND)
async def cancel_job(project_id: ProjectId, job_id: JobId, jobs: Jobs):
    """Cancel a job. A queued job is cancelled at once; a running one stops
    after the document it is on (documents already indexed stay), then
    becomes ``cancelled`` with a partial result. A finished job is returned
    unchanged."""
    job = await run_in_threadpool(jobs.cancel, project_id, job_id)
    if job is None:
        raise _not_found(project_id, job_id)
    return job.to_dict()
