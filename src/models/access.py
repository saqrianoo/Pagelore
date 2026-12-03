"""Document access lists.

A document's ``acl`` names who may see it: ``user:<id>`` and
``group:<name>`` entries. NULL means public (the default, and what every
document had before access lists existed). A caller is restricted when it
has an identity (a key bound to a user, or ``user`` / ``groups`` sent with
the request): it sees public documents and those whose access list shares
an entry with its principals (its user and groups). Unrestricted callers
(unbound keys that send no identity: trusted back ends) see everything.

This mirrors Onyx's model (prefixed ACL strings, visibility = overlap), with
Pagelore's own prefixes; external systems sync access by writing these lists
and the stored groups (see docs/configuration/permissions.md)."""
import re
from dataclasses import dataclass, field
from typing import Iterable, List, Optional, Sequence

USER_PREFIX = "user:"
GROUP_PREFIX = "group:"

MAX_ID_LENGTH = 256
MAX_GROUP_NAME_LENGTH = 128
# Most entries in one access list (users + groups), and groups in one request.
MAX_ACL_ENTRIES = 1000
MAX_REQUEST_GROUPS = 200

# Group names: letters, digits and . _ - : @ / (e.g. "legal", "drive:team-a").
GROUP_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@/-]*$")


def check_user_id(user_id: str) -> str:
    """A user id as given (an email, a subject claim, ...): 1-256
    characters, no control characters, no surrounding spaces."""
    if not isinstance(user_id, str):
        raise ValueError("A user id is a string.")
    value = user_id.strip()
    if not value or len(value) > MAX_ID_LENGTH:
        raise ValueError(f"A user id has 1 to {MAX_ID_LENGTH} characters.")
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError("A user id can't contain control characters.")
    return value


def check_group_name(name: str) -> str:
    if not isinstance(name, str):
        raise ValueError("A group name is a string.")
    value = name.strip()
    if not value or len(value) > MAX_GROUP_NAME_LENGTH or not GROUP_NAME_PATTERN.match(value):
        raise ValueError(f"Bad group name '{name[:80]}': 1 to {MAX_GROUP_NAME_LENGTH} "
                         "letters, digits or . _ - : @ /, starting with a letter or digit.")
    return value


def _unique(values: Iterable[str]) -> List[str]:
    return sorted(set(values))


@dataclass(frozen=True)
class Access:
    """Who may see a document, as given to the API."""

    public: bool = True
    users: Sequence[str] = ()
    groups: Sequence[str] = ()

    @classmethod
    def from_dict(cls, data: dict) -> "Access":
        """``{"public": bool, "users": [...], "groups": [...]}``; ``public``
        defaults to false when users or groups are given, else true.
        ValueError for a bad id, a public list that names users / groups,
        or too many entries."""
        if not isinstance(data, dict):
            raise ValueError("access is an object: {\"public\": ..., \"users\": [...], "
                             "\"groups\": [...]}.")
        unknown = set(data) - {"public", "users", "groups"}
        if unknown:
            raise ValueError(f"Unknown access field(s): {', '.join(sorted(unknown))}.")
        users = data.get("users") or []
        groups = data.get("groups") or []
        if not isinstance(users, list) or not isinstance(groups, list):
            raise ValueError("access.users and access.groups are lists.")
        public = data.get("public")
        if public is None:
            public = not users and not groups
        if not isinstance(public, bool):
            raise ValueError("access.public is true or false.")
        if public and (users or groups):
            raise ValueError("A public document is visible to everyone: give users / groups "
                             "with public false (or leave public out).")
        users = _unique(check_user_id(u) for u in users)
        groups = _unique(check_group_name(g) for g in groups)
        if len(users) + len(groups) > MAX_ACL_ENTRIES:
            raise ValueError(f"An access list has at most {MAX_ACL_ENTRIES} users and groups.")
        return cls(public=public, users=tuple(users), groups=tuple(groups))

    def to_acl(self) -> Optional[List[str]]:
        """The stored form: None (public) or the sorted entries."""
        if self.public:
            return None
        return [USER_PREFIX + u for u in self.users] + [GROUP_PREFIX + g for g in self.groups]

    def to_dict(self) -> dict:
        return {"public": self.public, "users": list(self.users), "groups": list(self.groups)}


PUBLIC = Access()


@dataclass(frozen=True)
class Viewer:
    """A restricted caller: a user (None when only groups were sent) and
    the groups it is in (sent with the request and / or stored)."""

    user_id: Optional[str] = None
    groups: Sequence[str] = field(default_factory=tuple)
    # True for a key bound to a user (its identity can't be changed per request).
    bound: bool = False

    @property
    def principals(self) -> List[str]:
        """The access-list entries that let it see a document."""
        entries = [GROUP_PREFIX + g for g in sorted(set(self.groups))]
        if self.user_id is not None:
            entries.insert(0, USER_PREFIX + self.user_id)
        return entries

    def can_see(self, acl: Optional[Sequence[str]]) -> bool:
        return acl is None or bool(set(acl) & set(self.principals))

    def to_dict(self) -> dict:
        return {"user_id": self.user_id, "groups": sorted(set(self.groups)),
                "bound": self.bound}
