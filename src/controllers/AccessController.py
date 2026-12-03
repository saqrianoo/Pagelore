"""Who a request may see (its ``Viewer``), and the stored access groups."""
from typing import List, Optional, Sequence, Tuple

from starlette.concurrency import run_in_threadpool

from .AuthController import Principal
from .BaseController import BaseController
from models import AccessGroupModel
from models.access import MAX_REQUEST_GROUPS, Viewer, check_group_name, check_user_id


class AccessDeniedError(PermissionError):
    """The request asks for something its key may not do (e.g. a key bound
    to a user sending another identity)."""


class GroupNotFoundError(LookupError):
    def __init__(self, name: str):
        super().__init__(f"Access group '{name}' does not exist.")


def _clean_groups(groups: Optional[Sequence[str]]) -> List[str]:
    groups = list(groups or [])
    if len(groups) > MAX_REQUEST_GROUPS:
        raise ValueError(f"At most {MAX_REQUEST_GROUPS} groups per request.")
    return sorted({check_group_name(g) for g in groups})


class AccessController(BaseController):
    def __init__(self, group_model: AccessGroupModel):
        super().__init__()
        self.group_model = group_model

    # ------------------------- the caller -------------------------

    def resolve_viewer(self, principal: Principal, user_id: Optional[str] = None,
                       groups: Optional[Sequence[str]] = None) -> Optional[Viewer]:
        """The restricted identity a request runs as, or None (unrestricted).

        * A key bound to a user is always that user, with its stored
          groups; sending another user, or any groups, is refused.
        * Otherwise ``user_id`` and / or ``groups`` (from the caller's
          identity provider) make the request restricted; a user's stored
          groups are added to the groups sent.
        * Otherwise the request is unrestricted (a trusted back end).

        Synchronous (it may query Postgres)."""
        if principal.user_id is not None:
            if user_id is not None and check_user_id(user_id) != principal.user_id:
                raise AccessDeniedError("This key is bound to a user; it can't search as "
                                        "another user.")
            if groups:
                raise AccessDeniedError("This key is bound to a user; its groups are the "
                                        "user's stored groups and can't be sent.")
            return Viewer(user_id=principal.user_id,
                          groups=tuple(self.group_model.groups_of(principal.user_id)),
                          bound=True)
        if user_id is None and groups is None:
            return None
        clean_groups = _clean_groups(groups)
        if user_id is not None:
            user_id = check_user_id(user_id)
            clean_groups = sorted(set(clean_groups) | set(self.group_model.groups_of(user_id)))
        return Viewer(user_id=user_id, groups=tuple(clean_groups))

    async def viewer(self, principal: Principal, user_id: Optional[str] = None,
                     groups: Optional[Sequence[str]] = None) -> Optional[Viewer]:
        return await run_in_threadpool(self.resolve_viewer, principal, user_id, groups)

    # ------------------------- groups -------------------------

    async def put_group(self, name: str, members: Optional[Sequence[str]],
                        description: Optional[str] = None) -> Tuple[dict, bool]:
        name = check_group_name(name)
        members = None if members is None else [check_user_id(m) for m in members]

        def put():
            group, created = self.group_model.put_group(name, members, description)
            return self.group_model.group_dict(group, with_members=True), created
        return await run_in_threadpool(put)

    async def get_group(self, name: str) -> dict:
        def get():
            group = self.group_model.get_group(name)
            if group is None:
                raise GroupNotFoundError(name)
            return self.group_model.group_dict(group, with_members=True)
        return await run_in_threadpool(get)

    async def list_groups(self, page: int, page_size: int) -> Tuple[List[dict], int]:
        return await run_in_threadpool(self.group_model.list_groups, page, page_size)

    async def delete_group(self, name: str) -> None:
        if not await run_in_threadpool(self.group_model.delete_group, name):
            raise GroupNotFoundError(name)

    async def add_members(self, name: str, members: Sequence[str]) -> int:
        members = [check_user_id(m) for m in members]
        added = await run_in_threadpool(self.group_model.add_members, name, members)
        if added is None:
            raise GroupNotFoundError(name)
        return added

    async def remove_members(self, name: str, members: Sequence[str]) -> int:
        members = [check_user_id(m) for m in members]
        removed = await run_in_threadpool(self.group_model.remove_members, name, members)
        if removed is None:
            raise GroupNotFoundError(name)
        return removed

    async def groups_of(self, user_id: str) -> List[str]:
        return await run_in_threadpool(self.group_model.groups_of, check_user_id(user_id))
