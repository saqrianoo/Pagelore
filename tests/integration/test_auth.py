"""API keys end to end: AUTH_ENABLED, the ADMIN_API_KEY, keys with scopes
and projects, expiry and revocation."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from controllers import AuthSetupError

ADMIN_API_KEY = "pl_test-admin-key-0123456789abcdefghijklmnop"
V1 = "/api/v1"


@pytest.fixture
def auth(api, monkeypatch):
    """Authentication on, with the ADMIN_API_KEY; ``auth.key(...)`` makes keys."""
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("ADMIN_API_KEY", ADMIN_API_KEY)
    return Auth(api)


def execute(api, statement, **params):
    with api.env.engine.begin() as connection:
        connection.execute(text(statement), params)


def bearer(key):
    return {"Authorization": f"Bearer {key}"}


class Auth:
    def __init__(self, api):
        self.api = api
        self.client = api.client
        self.admin = bearer(ADMIN_API_KEY)

    def key(self, name="app", expect=201, **body):
        response = self.client.post(f"{V1}/auth/keys", json={"name": name, **body},
                                    headers=self.admin)
        assert response.status_code == expect, response.text
        return response.json()

    def project(self, name):
        response = self.client.post(f"{V1}/projects", json={"project_name": name},
                                    headers=self.admin)
        assert response.status_code == 201, response.text
        return response.json()["project_id"]

    def status(self, method, path, key=None, **kwargs):
        headers = bearer(key) if key else {}
        return self.client.request(method, f"{V1}{path}", headers=headers, **kwargs).status_code


def test_auth_off_allows_everything(api):
    me = api.client.get(f"{V1}/auth/me").json()
    assert me == {"auth_enabled": False, "kind": "anonymous", "scope": "admin",
                  "project_ids": None, "key_id": None, "name": None, "user_id": None}
    assert api.client.get(f"{V1}/auth/keys").status_code == 200
    api.create_project("open")


def test_a_key_is_required(auth):
    assert auth.status("GET", "/") == 200  # the liveness and health checks stay public
    health = auth.client.get(f"{V1}/health")
    assert health.status_code == 200, health.text
    assert health.json()["status"] == "ok"
    assert set(health.json()["checks"]) == {"database", "vector_db"}
    response = auth.client.get(f"{V1}/projects")
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert auth.status("GET", "/projects", "pl_not-a-key") == 401
    assert auth.client.get(f"{V1}/projects",
                           headers={"Authorization": "Basic abc"}).status_code == 401
    assert auth.status("GET", "/projects", ADMIN_API_KEY) == 200
    assert auth.client.get(f"{V1}/projects",
                           headers={"X-API-Key": ADMIN_API_KEY}).status_code == 200


def test_create_list_get_and_delete_keys(auth):
    created = auth.key("ci", scope="write", expires_in_days=30)
    key = created.pop("key")
    assert key.startswith("pl_") and created["prefix"] == key[:11]
    assert created["scope"] == "write" and created["project_ids"] is None
    assert created["expired"] is False and created["last_used_at"] is None
    assert created["expires_at"] is not None
    # Only the hash is stored.
    assert auth.api.sql("select count(*) from api_keys where key_hash = :k", k=key) == 0

    listed = auth.client.get(f"{V1}/auth/keys", headers=auth.admin).json()
    assert listed["total"] == 1 and "key" not in listed["keys"][0]
    assert listed["keys"][0]["id"] == created["id"]

    me = auth.client.get(f"{V1}/auth/me", headers={"X-API-Key": key}).json()
    assert me == {"auth_enabled": True, "kind": "api_key", "scope": "write",
                  "project_ids": None, "key_id": created["id"], "name": "ci",
                  "user_id": None}
    got = auth.client.get(f"{V1}/auth/keys/{created['id']}", headers=auth.admin).json()
    assert got["last_used_at"] is not None

    assert auth.status("DELETE", f"/auth/keys/{created['id']}", ADMIN_API_KEY) == 204
    assert auth.status("GET", "/auth/me", key) == 401  # revoked
    assert auth.status("GET", f"/auth/keys/{created['id']}", ADMIN_API_KEY) == 404
    assert auth.status("DELETE", f"/auth/keys/{created['id']}", ADMIN_API_KEY) == 404


def test_create_key_validation(auth):
    pid = auth.project("p")
    assert "admin" in auth.key(scope="admin", project_ids=[pid], expect=400)["detail"]
    auth.key(scope="read", project_ids=[pid, 999], expect=404)
    auth.key(name="   ", expect=422)
    auth.key(project_ids=[], expect=422)
    auth.key(scope="owner", expect=422)
    auth.key(expires_in_days=0, expect=422)
    assert auth.api.sql("select count(*) from api_keys") == 0


def test_scopes(auth):
    pid = auth.project("docs")
    read = auth.key("reader", scope="read")["key"]
    write = auth.key("writer", scope="write")["key"]
    admin = auth.key("admin", scope="admin")["key"]

    # read: GETs and the POSTs that only read.
    assert auth.status("GET", f"/projects/{pid}", read) == 200
    assert auth.status("GET", f"/projects/{pid}/documents", read) == 200
    assert auth.status("POST", f"/projects/{pid}/retrieve", read,
                       json={"query": "hello"}) == 200
    assert auth.status("POST", "/retrieve", read,
                       json={"project_ids": [pid], "query": "hello"}) == 200
    assert auth.status("POST", "/embeddings", read, json={"texts": ["hello"]}) != 403
    assert auth.status("POST", "/projects", read, json={"project_name": "x"}) == 403
    assert auth.status("DELETE", f"/projects/{pid}", read) == 403
    assert auth.status("GET", "/auth/keys", read) == 403

    # write: also changes, but not keys or the raw vector DB API.
    assert auth.status("PATCH", f"/projects/{pid}", write, json={"description": "d"}) == 200
    assert auth.status("POST", "/projects", write, json={"project_name": "w"}) == 201
    assert auth.status("GET", "/auth/keys", write) == 403
    assert auth.status("POST", "/auth/keys", write, json={"name": "x"}) == 403
    assert auth.status("GET", "/vectordb/collections", write) == 403

    # admin: everything.
    assert auth.status("GET", "/auth/keys", admin) == 200
    assert auth.status("GET", "/vectordb/collections", admin) != 403

    response = auth.client.delete(f"{V1}/projects/{pid}", headers=bearer(read))
    assert "'read' scope" in response.json()["detail"]


def test_project_limited_key(auth):
    mine = auth.project("mine")
    other = auth.project("other")
    key = auth.key("tenant", scope="write", project_ids=[mine])["key"]

    assert auth.status("GET", f"/projects/{mine}", key) == 200
    assert auth.status("GET", f"/projects/{other}", key) == 403
    assert auth.status("GET", f"/projects/{other}/documents", key) == 403
    assert auth.status("POST", f"/projects/{other}/retrieve", key, json={"query": "q"}) == 403
    assert auth.status("GET", "/projects/12345", key) == 403  # existence is not revealed

    listed = auth.client.get(f"{V1}/projects", headers=bearer(key)).json()
    assert [p["project_id"] for p in listed["projects"]] == [mine] and listed["total"] == 1

    assert auth.status("POST", "/retrieve", key,
                       json={"project_ids": [mine], "query": "q"}) == 200
    response = auth.client.post(f"{V1}/retrieve", headers=bearer(key),
                                json={"project_ids": [mine, other], "query": "q"})
    assert response.status_code == 403 and str(other) in response.json()["detail"]

    assert auth.status("POST", "/projects", key, json={"project_name": "new"}) == 403
    me = auth.client.get(f"{V1}/auth/me", headers=bearer(key)).json()
    assert me["project_ids"] == [mine]


def test_expired_key(auth):
    created = auth.key("old")
    assert auth.status("GET", "/auth/me", created["key"]) == 200
    execute(auth.api, "update api_keys set expires_at = :t where id = :i",
            t=datetime.now(timezone.utc) - timedelta(seconds=1), i=created["id"])
    assert auth.status("GET", "/auth/me", created["key"]) == 401
    got = auth.client.get(f"{V1}/auth/keys/{created['id']}", headers=auth.admin).json()
    assert got["expired"] is True


def test_keys_work_without_admin_api_key(auth, monkeypatch):
    admin = auth.key("first admin", scope="admin")["key"]
    monkeypatch.delenv("ADMIN_API_KEY")
    assert auth.status("GET", "/auth/me", ADMIN_API_KEY) == 401
    assert auth.status("GET", "/auth/keys", admin) == 200


def test_startup_check(auth, monkeypatch):
    import main
    from utils.config import get_settings

    db_client = auth.api.env.app.state.db_client
    main.check_authentication(get_settings(), db_client)  # ADMIN_API_KEY

    monkeypatch.setenv("ADMIN_API_KEY", "too-short")
    with pytest.raises(AuthSetupError, match="at least"):
        main.check_authentication(get_settings(), db_client)

    monkeypatch.delenv("ADMIN_API_KEY")
    with pytest.raises(AuthSetupError, match="no way in"):
        main.check_authentication(get_settings(), db_client)
    execute(auth.api, "insert into api_keys (name, key_prefix, key_hash, scope) "
                      "values ('a', 'pl_x', 'h', 'admin')")
    main.check_authentication(get_settings(), db_client)  # an admin key in the DB

    monkeypatch.setenv("AUTH_ENABLED", "false")
    main.check_authentication(get_settings(), db_client)  # only warns
