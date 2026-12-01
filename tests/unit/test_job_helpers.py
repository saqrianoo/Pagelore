"""Background-job helpers that need no database: which errors a job shows
as they are, and stopping the worker at shutdown."""
import asyncio
import logging
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from controllers import JobController
from controllers.UserErrors import USER_ERRORS
from routes.errors import ingestion_http_errors


def make(cls):
    """An instance with a known message (whatever its constructor takes)."""
    error = cls.__new__(cls)
    Exception.__init__(error, f"{cls.__name__} says why")
    return error


@pytest.mark.parametrize("cls", USER_ERRORS, ids=lambda cls: cls.__name__)
def test_a_job_shows_user_errors_as_the_api_does(cls):
    error = make(cls)
    controller = SimpleNamespace(logger=logging.getLogger("test"))
    assert JobController.error_message(controller, 1, error) == str(error)
    with pytest.raises(HTTPException) as raised:
        with ingestion_http_errors("test"):
            raise error
    assert raised.value.detail == str(error)


def test_the_job_worker_stops_off_the_event_loop():
    import main
    seen = []

    class Worker:
        def stop(self):
            try:
                asyncio.get_running_loop()
                seen.append("event loop")
            except RuntimeError:
                seen.append("thread")

    app = SimpleNamespace(state=SimpleNamespace(job_worker=Worker()))
    asyncio.run(main.stop_job_worker(app))
    assert seen == ["thread"]
    asyncio.run(main.stop_job_worker(SimpleNamespace(state=SimpleNamespace(job_worker=None))))


def test_an_import_reports_its_progress_at_most_once_a_second(monkeypatch):
    import sys
    from controllers import JobRun
    module = sys.modules["controllers.JobController"]
    reports = []
    run = JobRun(job_id=1, project_id=1, kind="url", payload={}, attempts=1,
                 should_stop=lambda: False, report=reports.append)
    stop = run.importing()
    assert [stop() for _ in range(5)] == [False] * 5
    assert reports == [{"stage": "importing", "imported": 0}]

    monkeypatch.setattr(module, "IMPORT_REPORT_SECONDS", 0)
    stop = run.importing()
    for _ in range(3):
        stop()
    assert len(reports) == 4 and reports[-1] == {"stage": "importing", "imported": 2}
