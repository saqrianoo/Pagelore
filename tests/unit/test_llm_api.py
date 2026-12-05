"""GET /api/v1/llm/model and POST /api/v1/llm/check with a fake LLM (no
database, no network)."""
import pytest
from fastapi.testclient import TestClient

from fakes import make_fake_llm


@pytest.fixture
def app():
    import main

    app = main.app
    saved = getattr(app.state, "llm_client", None)
    app.state.llm_client = None
    try:
        yield app
    finally:
        app.state.llm_client = saved


@pytest.fixture
def client(app):
    return TestClient(app)  # no `with`: the lifespan (databases) does not run


def test_not_configured(client):
    response = client.get("/api/v1/llm/model")
    assert response.status_code == 409 and "LLM_PROVIDER" in response.json()["detail"]
    assert client.post("/api/v1/llm/check").status_code == 409


def test_model_info(app, client):
    app.state.llm_client = make_fake_llm(temperature=0.1, max_tokens=512)
    assert client.get("/api/v1/llm/model").json() == {
        "provider": "OPENAI_COMPATIBLE", "model": "fake-llm", "max_tokens": 512,
        "temperature": 0.1, "structured_output": "schema"}


def test_check_ok(app, client):
    llm = make_fake_llm(['{"ok": true}'])
    app.state.llm_client = llm
    body = client.post("/api/v1/llm/check").json()
    assert body["ok"] is True and body["attempts"] == 1 and "error" not in body
    assert (body["input_tokens"], body["output_tokens"]) == (10, 5)
    assert body["finish_reason"] == "stop" and body["latency_ms"] >= 0
    assert llm.requests[0].json_schema["required"] == ["ok"]


def test_check_failure_is_reported_without_the_key(app, client):
    llm = make_fake_llm([PermissionError("invalid key sk-secret-123")])
    llm.api_key = "sk-secret-123"
    app.state.llm_client = llm
    response = client.post("/api/v1/llm/check")
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is False and "invalid key ***" in body["error"]
    assert "sk-secret-123" not in response.text and "attempts" not in body


def test_check_with_invalid_json(app, client):
    app.state.llm_client = make_fake_llm(["no json"])
    body = client.post("/api/v1/llm/check").json()
    assert body["ok"] is False and "valid JSON" in body["error"]


def test_check_uses_the_configured_max_tokens(app, client):
    # A thinking model needs room before its reply: no small cap of its own.
    llm = make_fake_llm(['{"ok": true}'], max_tokens=4096)
    app.state.llm_client = llm
    assert client.post("/api/v1/llm/check").json()["ok"] is True
    assert llm.requests[0].max_tokens == 4096
