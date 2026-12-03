"""API keys without a database: scopes, keys, the Authorize dependency on
every router, and the startup check."""
from types import SimpleNamespace

import pytest
from fastapi.params import Depends as DependsParam
from fastapi.routing import APIRoute

from controllers import ADMIN_KEY, ANONYMOUS, AuthController, AuthSetupError, Principal
from controllers.AuthController import (KEY_PREFIX, MIN_ADMIN_KEY_LENGTH, SHOWN_PREFIX_LENGTH,
                                        generate_key, hash_key)
from models.enums import ApiKeyScopeEnum as Scope
from routes.auth import Authorize, access, check_project_access, required_scope

READ, WRITE, ADMIN = Scope.READ, Scope.WRITE, Scope.ADMIN


# ------------------------- scopes -------------------------

@pytest.mark.parametrize("have, need, allowed", [
    (READ, READ, True), (READ, WRITE, False), (READ, ADMIN, False),
    (WRITE, READ, True), (WRITE, WRITE, True), (WRITE, ADMIN, False),
    (ADMIN, READ, True), (ADMIN, WRITE, True), (ADMIN, ADMIN, True),
])
def test_scope_levels(have, need, allowed):
    assert have.allows(need) is allowed
    assert Principal(scope=have).allows(need) is allowed


def test_principal_projects():
    limited = Principal(scope=READ, project_ids=frozenset({1, 2}))
    assert limited.can_use_project(1) and not limited.can_use_project(3)
    assert not limited.all_projects
    assert Principal(scope=READ).all_projects and Principal(scope=READ).can_use_project(99)
    assert ANONYMOUS.scope is ADMIN and ANONYMOUS.all_projects
    assert ADMIN_KEY.scope is ADMIN and ADMIN_KEY.kind == "admin_key"


def test_check_project_access():
    limited = Principal(scope=WRITE, project_ids=frozenset({1}))
    check_project_access(limited, [1, 1])
    check_project_access(Principal(scope=READ), [5, 6])
    with pytest.raises(Exception) as error:
        check_project_access(limited, [1, 3, 2])
    assert error.value.status_code == 403
    assert "projects 2, 3" in error.value.detail


# ------------------------- keys -------------------------

def test_generated_keys():
    keys = {generate_key() for _ in range(50)}
    assert len(keys) == 50
    for key in keys:
        assert key.startswith(KEY_PREFIX) and len(key) == len(KEY_PREFIX) + 43
        assert len(key[:SHOWN_PREFIX_LENGTH]) <= 16  # fits ApiKey.key_prefix


def test_hash_key():
    assert hash_key("abc") == hash_key("abc")
    assert hash_key("abc") != hash_key("abd")
    assert len(hash_key("abc")) == 64 and "abc" not in hash_key("abc")


class FakeKeys:
    def __init__(self, admins=0, record=None):
        self.admins = admins
        self.record = record
        self.looked_up = []

    def count_active_admin_keys(self, now):
        return self.admins

    def find_active_key(self, key_hash, now):
        self.looked_up.append(key_hash)
        return self.record


def controller(**kwargs):
    return AuthController(api_key_model=FakeKeys(**kwargs), project_model=None)


def test_authenticate():
    admin_key = "x" * MIN_ADMIN_KEY_LENGTH
    assert controller().authenticate(admin_key, admin_key) is ADMIN_KEY

    record = SimpleNamespace(id=7, name="ci", scope="write", project_ids=[3, 4], user_id=None)
    auth = controller(record=record)
    principal = auth.authenticate("pl_abc", admin_key)
    assert principal == Principal(scope=WRITE, project_ids=frozenset({3, 4}), kind="api_key",
                                  key_id=7, name="ci")
    assert auth.api_key_model.looked_up == [hash_key("pl_abc")]  # only the hash is used

    unlimited = SimpleNamespace(id=8, name="all", scope="read", project_ids=None,
                                user_id="ana@acme.com")
    bound = controller(record=unlimited).authenticate("pl_abc", None)
    assert bound.all_projects and bound.user_id == "ana@acme.com"
    assert controller().authenticate("pl_unknown", None) is None


def test_check_setup():
    assert controller().check_setup("k" * MIN_ADMIN_KEY_LENGTH) == "ADMIN_API_KEY"
    with pytest.raises(AuthSetupError, match="at least 32"):
        controller(admins=5).check_setup("short")
    assert controller(admins=2).check_setup(None) == "2 admin key(s)"
    with pytest.raises(AuthSetupError, match="no way in"):
        controller().check_setup(None)


# ------------------------- required scope -------------------------

def fake_request(method, endpoint=None):
    return SimpleNamespace(method=method, scope={"endpoint": endpoint})


def test_required_scope_by_method():
    assert required_scope(fake_request("GET"), READ) is READ
    assert required_scope(fake_request("HEAD"), READ) is READ
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        assert required_scope(fake_request(method), READ) is WRITE


def test_required_scope_marker_and_minimum():
    @access(READ)
    def search():
        pass

    @access(ADMIN)
    def manage():
        pass

    assert required_scope(fake_request("POST", search), READ) is READ
    assert required_scope(fake_request("GET", manage), READ) is ADMIN
    # The router's minimum is a floor.
    assert required_scope(fake_request("POST", search), ADMIN) is ADMIN
    assert required_scope(fake_request("GET"), WRITE) is WRITE


# ------------------------- every route is protected -------------------------

def _authorize(route):
    found = [d.dependency for d in route.dependencies
             if isinstance(d, DependsParam) and isinstance(d.dependency, Authorize)]
    return found[0] if found else None


def _api_routes():
    import routes

    routers = {name: getattr(routes, name) for name in dir(routes) if name.endswith("_router")}
    assert "base_router" in routers and "auth_router" in routers
    for name, router in routers.items():
        for route in router.routes:
            if isinstance(route, APIRoute):
                yield name, route


def test_every_router_but_health_needs_a_key():
    unprotected = [f"{name}: {route.path}" for name, route in _api_routes()
                   if name != "base_router" and _authorize(route) is None]
    assert unprotected == []
    assert all(_authorize(route) is None for name, route in _api_routes()
               if name == "base_router")


def test_scopes_of_endpoints():
    scopes = {}
    for name, route in _api_routes():
        authorize = _authorize(route)
        if authorize is None:
            continue
        for method in route.methods:
            request = fake_request(method, route.endpoint)
            scopes[(method, route.path)] = required_scope(request, authorize.minimum)

    v1 = "/api/v1"
    # POSTs that only read.
    for path in (f"{v1}/projects/{{project_id}}/retrieve", f"{v1}/retrieve", f"{v1}/rerank",
                 f"{v1}/embeddings"):
        assert scopes[("POST", path)] is READ, path
    assert scopes[("POST", f"{v1}/projects")] is WRITE
    assert scopes[("GET", f"{v1}/projects")] is READ
    # Managing keys and access groups, and the raw vector DB API, need admin, whatever
    # the method.
    admin = [key for key, scope in scopes.items() if scope is ADMIN]
    assert all(path.startswith((f"{v1}/auth/keys", f"{v1}/vectordb", f"{v1}/access"))
               for _, path in admin)
    assert scopes[("GET", f"{v1}/access/groups")] is ADMIN
    assert scopes[("GET", f"{v1}/access/users/{{user_id}}/groups")] is ADMIN
    assert scopes[("PUT", f"{v1}/projects/{{project_id}}/documents/access")] is WRITE
    assert all(scope is ADMIN for (_, path), scope in scopes.items()
               if path.startswith((f"{v1}/auth/keys", f"{v1}/vectordb")))
    assert scopes[("GET", f"{v1}/auth/me")] is READ


def test_openapi_security_schemes():
    import main

    schema = main.app.openapi()
    assert {"Bearer", "APIKey"} <= set(schema["components"]["securitySchemes"])
    health = schema["paths"]["/api/v1/"]["get"]
    assert not health.get("security")
    retrieve = schema["paths"]["/api/v1/projects/{project_id}/retrieve"]["post"]
    assert {"Bearer": []} in retrieve["security"] and {"APIKey": []} in retrieve["security"]
