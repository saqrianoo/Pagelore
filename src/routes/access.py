"""Access groups: named sets of users that document access lists can name
(``groups``). Admin keys only: groups decide what users see in every
project.

``PUT /access/groups/{name}`` creates or replaces a group, members included,
so a sync job (from Google Drive, Confluence, an IdP, ...) can send each
group's full member list on every run, like Onyx's external group sync."""
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Response, status

from controllers import AccessController
from models.enums import ApiKeyScopeEnum
from .auth import Authorize
from .dependencies import get_access_controller
from .errors import ingestion_http_errors
from .schemas.access import (GroupListResponse, GroupResponse, MembersChangedResponse,
                             MembersRequest, PutGroupRequest, PutGroupResponse,
                             UserGroupsResponse)

access_router = APIRouter(
    prefix="/api/v1/access",
    tags=["api_v1", "access"],
    dependencies=[Depends(Authorize(ApiKeyScopeEnum.ADMIN))],
)

Access = Annotated[AccessController, Depends(get_access_controller)]
GroupName = Annotated[str, Path(min_length=1, max_length=128)]
UserId = Annotated[str, Path(min_length=1, max_length=256)]

GROUP_NOT_FOUND = {404: {"description": "Group not found."}}


@access_router.put("/groups/{name}", response_model=PutGroupResponse,
                   responses={400: {"description": "A bad group name or user id."}})
async def put_group(name: GroupName, request: PutGroupRequest, response: Response,
                    access: Access):
    """Create a group, or update it. ``members`` replaces the group's users
    (omit it to keep them). Responds 201 when the group is new."""
    with ingestion_http_errors("Put access group"):
        group, created = await access.put_group(name, request.members, request.description)
    if created:
        response.status_code = status.HTTP_201_CREATED
    return {**group, "created": created}


@access_router.get("/groups", response_model=GroupListResponse)
async def list_groups(access: Access, page: Annotated[int, Query(ge=1)] = 1,
                      page_size: Annotated[int, Query(ge=1, le=200)] = 50):
    """The groups by name, with their member counts."""
    with ingestion_http_errors("List access groups"):
        groups, total = await access.list_groups(page, page_size)
    return {"groups": groups, "total": total, "page": page, "page_size": page_size}


@access_router.get("/groups/{name}", response_model=GroupResponse, responses=GROUP_NOT_FOUND)
async def get_group(name: GroupName, access: Access):
    """A group with its members."""
    with ingestion_http_errors("Get access group"):
        return await access.get_group(name)


@access_router.delete("/groups/{name}", status_code=status.HTTP_204_NO_CONTENT,
                      responses=GROUP_NOT_FOUND)
async def delete_group(name: GroupName, access: Access):
    """Delete a group. Documents whose access lists name it keep the entry,
    which then lets no one in through it (put the group back to restore
    access)."""
    with ingestion_http_errors("Delete access group"):
        await access.delete_group(name)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@access_router.post("/groups/{name}/members", response_model=MembersChangedResponse,
                    responses=GROUP_NOT_FOUND)
async def add_members(name: GroupName, request: MembersRequest, access: Access):
    """Add users to a group."""
    with ingestion_http_errors("Add group members"):
        added = await access.add_members(name, request.users)
    return {"name": name, "changed": added}


@access_router.post("/groups/{name}/members/remove", response_model=MembersChangedResponse,
                    responses=GROUP_NOT_FOUND)
async def remove_members(name: GroupName, request: MembersRequest, access: Access):
    """Remove users from a group."""
    with ingestion_http_errors("Remove group members"):
        removed = await access.remove_members(name, request.users)
    return {"name": name, "changed": removed}


@access_router.get("/users/{user_id}/groups", response_model=UserGroupsResponse)
async def user_groups(user_id: UserId, access: Access):
    """The stored groups a user is in (what a request for this user adds)."""
    with ingestion_http_errors("User groups"):
        groups = await access.groups_of(user_id)
    return {"user_id": user_id, "groups": groups}
