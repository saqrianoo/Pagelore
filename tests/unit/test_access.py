"""Document access lists, viewers and how a request's identity is resolved."""
import pytest
from pydantic import ValidationError

from controllers.AccessController import AccessController, AccessDeniedError
from controllers.AuthController import Principal
from models.access import PUBLIC, Access, Viewer, check_group_name, check_user_id
from models.db_schemes.pagelore.schemes.document import access_dict
from models.enums import ApiKeyScopeEnum
from routes.schemas.access import DocumentAccess, RequestIdentity


def test_access_from_dict():
    assert Access.from_dict({}) == PUBLIC and PUBLIC.to_acl() is None
    assert Access.from_dict({"public": True}).to_acl() is None
    restricted = Access.from_dict({"users": ["bo@acme.com", " ana@acme.com", "bo@acme.com"],
                                   "groups": ["legal"]})
    assert restricted.public is False
    assert restricted.users == ("ana@acme.com", "bo@acme.com")  # trimmed, unique, sorted
    assert restricted.to_acl() == ["user:ana@acme.com", "user:bo@acme.com", "group:legal"]
    assert restricted.to_dict() == {"public": False, "users": ["ana@acme.com", "bo@acme.com"],
                                    "groups": ["legal"]}
    # Hidden from every restricted caller.
    assert Access.from_dict({"public": False}).to_acl() == []
    assert Access.from_dict({"public": False, "users": ["a"]}).to_acl() == ["user:a"]


@pytest.mark.parametrize("data", [
    {"public": True, "users": ["a"]},           # public names no one
    {"users": "a"},                             # not a list
    {"users": [""]},
    {"users": ["a\nb"]},                        # control character
    {"users": ["x" * 257]},
    {"groups": ["-legal"]},                     # must start with a letter or digit
    {"groups": ["two words"]},
    {"public": "yes"},
    {"everyone": True},                         # unknown field
    {"users": [f"u{i}" for i in range(600)], "groups": [f"g{i}" for i in range(401)]},
    ["user:a"],
])
def test_bad_access(data):
    with pytest.raises(ValueError):
        Access.from_dict(data)


def test_ids_and_group_names():
    assert check_user_id("  ana@acme.com ") == "ana@acme.com"
    assert check_group_name("drive:team-a/eng.ops@x") == "drive:team-a/eng.ops@x"
    for bad in ("", " ", "\t"):
        with pytest.raises(ValueError):
            check_user_id(bad)
    with pytest.raises(ValueError):
        check_group_name("x" * 129)


def test_viewer_principals_and_can_see():
    viewer = Viewer(user_id="ana", groups=("legal", "eng", "legal"))
    assert viewer.principals == ["user:ana", "group:eng", "group:legal"]
    assert viewer.can_see(None)                            # public
    assert viewer.can_see(["group:legal", "user:bo"])
    assert not viewer.can_see(["user:bo"])
    assert not viewer.can_see([])                          # public false, no one
    groups_only = Viewer(groups=("legal",))
    assert groups_only.principals == ["group:legal"]
    assert not groups_only.can_see(["user:legal"])         # prefixes keep users and groups apart
    assert Viewer().principals == [] and Viewer().can_see(None)


def test_stored_acl_to_api():
    assert access_dict(None) == {"public": True, "users": [], "groups": []}
    assert access_dict(["group:b", "user:z", "group:a"]) == {
        "public": False, "users": ["z"], "groups": ["a", "b"]}
    assert access_dict([]) == {"public": False, "users": [], "groups": []}


# ------------------------- resolving the caller -------------------------

class FakeGroups:
    def __init__(self, memberships):
        self.memberships = memberships
        self.asked = []

    def groups_of(self, user_id):
        self.asked.append(user_id)
        return sorted(self.memberships.get(user_id, []))


def resolver(**memberships):
    return AccessController(FakeGroups(memberships))


UNBOUND = Principal(scope=ApiKeyScopeEnum.READ, key_id=1, name="backend")
BOUND = Principal(scope=ApiKeyScopeEnum.READ, key_id=2, name="ana", user_id="ana")


def test_no_identity_is_unrestricted():
    access = resolver()
    assert access.resolve_viewer(UNBOUND) is None
    assert access.group_model.asked == []  # nothing to look up


def test_sent_identity_adds_stored_groups():
    access = resolver(ana=["legal"])
    viewer = access.resolve_viewer(UNBOUND, " ana ", ["sales", "sales"])
    assert viewer == Viewer(user_id="ana", groups=("legal", "sales"))
    assert viewer.principals == ["user:ana", "group:legal", "group:sales"]
    # Groups alone: no stored groups to add.
    assert access.resolve_viewer(UNBOUND, None, ["sales"]) == Viewer(groups=("sales",))
    # An empty group list still makes the request restricted.
    assert access.resolve_viewer(UNBOUND, None, []) == Viewer()
    with pytest.raises(ValueError):
        access.resolve_viewer(UNBOUND, None, ["bad name"])
    with pytest.raises(ValueError):
        access.resolve_viewer(UNBOUND, None, [f"g{i}" for i in range(201)])


def test_bound_key_is_always_its_user():
    access = resolver(ana=["legal"])
    viewer = access.resolve_viewer(BOUND)
    assert viewer == Viewer(user_id="ana", groups=("legal",), bound=True)
    assert access.resolve_viewer(BOUND, "ana") == viewer  # its own id is fine
    with pytest.raises(AccessDeniedError):
        access.resolve_viewer(BOUND, "bo")
    with pytest.raises(AccessDeniedError):
        access.resolve_viewer(BOUND, None, ["admins"])


# ------------------------- request schemas -------------------------

def test_request_schemas():
    assert DocumentAccess(users=["ana"]).to_access().to_acl() == ["user:ana"]
    assert DocumentAccess().to_access() == PUBLIC
    for bad in ({"public": True, "groups": ["x"]}, {"groups": ["no spaces"]}, {"other": 1}):
        with pytest.raises(ValidationError):
            DocumentAccess(**bad)
    assert RequestIdentity(id="ana").groups is None
    assert RequestIdentity(groups=[]).id is None
    for bad in ({}, {"groups": ["no spaces"]}, {"id": "a\x00"}, {"id": "ana", "x": 1}):
        with pytest.raises(ValidationError):
            RequestIdentity(**bad)
