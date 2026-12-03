"""Document access lists, request identities and access groups."""
from datetime import datetime
from typing import Annotated, List, Optional

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from models.access import (MAX_ACL_ENTRIES, MAX_REQUEST_GROUPS, Access, check_group_name,
                           check_user_id)

UserId = Annotated[str, StringConstraints(min_length=1, max_length=256)]
GroupName = Annotated[str, StringConstraints(min_length=1, max_length=128)]

ACCESS_DESCRIPTION = (
    "Who may see the document: {\"public\": true} (everyone, the default), or users and / or "
    "groups, e.g. {\"users\": [\"ana@acme.com\"], \"groups\": [\"legal\"]}. Callers with no "
    "identity (unbound keys that send no user) see every document. Omitted: a new version "
    "keeps the previous version's access.")


class DocumentAccess(BaseModel):
    """Who may see a document."""

    model_config = ConfigDict(extra="forbid")

    public: Optional[bool] = Field(
        None, description="Visible to everyone. Default: true without users / groups, else "
                          "false. {\"public\": false} alone hides it from every restricted "
                          "caller.")
    users: List[UserId] = Field(default_factory=list, max_length=MAX_ACL_ENTRIES,
                                description="User ids (an email, a subject claim, ...).")
    groups: List[GroupName] = Field(default_factory=list, max_length=MAX_ACL_ENTRIES,
                                    description="Group names: stored groups (PUT "
                                                "/api/v1/access/groups/{name}) or groups "
                                                "your callers send with their requests.")

    @model_validator(mode="after")
    def _check(self):
        self.to_access()
        return self

    def to_access(self) -> Access:
        return Access.from_dict(self.model_dump(exclude_none=True))


class DocumentAccessOut(BaseModel):
    public: bool
    users: List[str] = Field(default_factory=list)
    groups: List[str] = Field(default_factory=list)


class RequestIdentity(BaseModel):
    """Who the request is for: only documents this user (or these groups)
    may see are used. A key bound to a user can't send another one."""

    model_config = ConfigDict(extra="forbid")

    id: Optional[UserId] = Field(None, description="The user's id; their stored groups are "
                                                   "added.")
    groups: Optional[List[GroupName]] = Field(
        None, max_length=MAX_REQUEST_GROUPS,
        description="Groups the user is in, from your identity provider (added to the "
                    "stored ones).")

    @model_validator(mode="after")
    def _check(self):
        if self.id is None and self.groups is None:
            raise ValueError("Give user.id and / or user.groups.")
        if self.id is not None:
            check_user_id(self.id)
        for group in self.groups or []:
            check_group_name(group)
        return self


# ------------------------- bulk access -------------------------

class DocumentAccessItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document_id: Optional[int] = Field(None, ge=1)
    external_id: Optional[Annotated[str, StringConstraints(min_length=1, max_length=2048)]] = \
        None
    access: DocumentAccess

    @model_validator(mode="after")
    def _one_key(self):
        if (self.document_id is None) == (self.external_id is None):
            raise ValueError("Give document_id or external_id.")
        return self


class SetAccessRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    documents: List[DocumentAccessItem] = Field(
        min_length=1, max_length=1000,
        description="Each document's access (every version of it: same external_id).")


class SetAccessResult(BaseModel):
    document_id: Optional[int] = None
    external_id: Optional[str] = None
    updated: List[int] = Field(description="The documents (versions) changed; empty when "
                                           "none matched.")


class SetAccessResponse(BaseModel):
    project_id: int
    results: List[SetAccessResult]
    updated: int = Field(description="Documents changed in all.")
    not_found: int = Field(description="Items that matched no document.")


# ------------------------- groups -------------------------

class PutGroupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: Optional[Annotated[str, StringConstraints(max_length=1000)]] = None
    members: Optional[List[UserId]] = Field(
        None, max_length=100_000,
        description="The group's users: replaces the members it had (a sync sends the full "
                    "list each time). Omitted: members are left as they are.")


class MembersRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    users: List[UserId] = Field(min_length=1, max_length=10_000)


class GroupResponse(BaseModel):
    name: str
    description: Optional[str] = None
    member_count: int
    members: Optional[List[str]] = None
    created_at: datetime
    updated_at: datetime


class PutGroupResponse(GroupResponse):
    created: bool


class GroupListResponse(BaseModel):
    groups: List[GroupResponse]
    total: int
    page: int
    page_size: int


class MembersChangedResponse(BaseModel):
    name: str
    changed: int = Field(description="Members added or removed (users already in / not in "
                                     "the group are not counted).")


class UserGroupsResponse(BaseModel):
    user_id: str
    groups: List[str]
