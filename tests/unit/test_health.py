"""GET /api/v1/health with fake Postgres and vector DB clients (no
database, no network)."""
import asyncio
import time
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient

from controllers import HealthController


class FakeSession:
    def __init__(self, fail):
        self.fail = fail

    def execute(self, statement):
        if self.fail:
            raise ConnectionRefusedError("postgres://user:secret@db:5432 refused")


def session_factory(fail=False):
    @contextmanager
    def session():
        yield FakeSession(fail)
    return session


class FakeVectorDB:
    def __init__(self, fail=False, delay=0.0):
        self.fail, self.delay, self.asked = fail, delay, []

    def is_collection_existed(self, name):
        self.asked.append(name)
        time.sleep(self.delay)
        if self.fail:
            raise OSError("qdrant at 10.0.0.5 is down")
        return False


@pytest.fixture
def client():
    import main

    state = main.app.state
    saved = {name: getattr(state, name) for name in ("db_client", "vectordb_client")
             if hasattr(state, name)}

    def use(db_client, vectordb_client):
        state.db_client, state.vectordb_client = db_client, vectordb_client
        return TestClient(main.app)
    yield use
    for name in ("db_client", "vectordb_client"):
        if name in saved:
            setattr(state, name, saved[name])
        elif hasattr(state, name):
            delattr(state, name)


def test_healthy(client):
    vectordb = FakeVectorDB()
    response = client(session_factory(), vectordb).get("/api/v1/health")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "ok" and body["app_name"] == "pagelore-tests"
    assert body["checks"]["database"]["ok"] and body["checks"]["vector_db"]["ok"]
    assert "error" not in body["checks"]["database"]
    assert vectordb.asked == ["pagelore_health_check"]


def test_a_failing_dependency_gives_503_without_details(client):
    response = client(session_factory(fail=True), FakeVectorDB()).get("/api/v1/health")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "unavailable"
    assert body["checks"]["database"] == {"ok": False, "error": "ConnectionRefusedError",
                                          "latency_ms": body["checks"]["database"]["latency_ms"]}
    assert body["checks"]["vector_db"]["ok"]
    assert "secret" not in response.text  # messages can carry hosts and passwords

    response = client(session_factory(), FakeVectorDB(fail=True)).get("/api/v1/health")
    assert response.status_code == 503 and "10.0.0.5" not in response.text
    assert response.json()["checks"]["vector_db"]["error"] == "OSError"


def test_not_started_yet(client):
    response = client(None, None).get("/api/v1/health")
    assert response.status_code == 503
    assert response.json()["checks"]["database"]["error"] == "RuntimeError"


def test_a_slow_dependency_times_out():
    controller = HealthController(session_factory(), FakeVectorDB(delay=0.5), timeout=0.05)
    checks = asyncio.run(controller.check())
    assert checks["database"]["ok"]
    assert checks["vector_db"] == {"ok": False, "error": "no answer within 0.05s",
                                   "latency_ms": checks["vector_db"]["latency_ms"]}
