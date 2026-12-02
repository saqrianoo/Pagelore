from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, Field, model_validator

from models.enums import ApiKeyScopeEnum


class CreateApiKeyRequest(BaseModel):
    name: str = Field(min_length=1, max_length=128,
                      description="What the key is for, e.g. the app that uses it.")
    scope: ApiKeyScopeEnum = Field(
        ApiKeyScopeEnum.READ,
        description="read: GET endpoints, retrieval, reranking and embeddings. write: also "
                    "create and change projects and documents. admin: also API keys and the "
                    "raw vector DB API.")
    project_ids: Optional[List[int]] = Field(
        None, min_length=1, max_length=1000,
        description="Limit the key to these projects (not for admin keys). Empty = every "
                    "project. A limited key can't create projects.")
    expires_in_days: Optional[int] = Field(None, ge=1, le=3650,
                                           description="Empty = never expires.")
    user_id: Optional[str] = Field(
        None, min_length=1, max_length=256,
        description="Bind the key to a user (read keys only): every request made with it "
                    "sees only the documents this user, or the user's stored groups, may "
                    "see. For keys handed to end-user apps.")

    @model_validator(mode="after")
    def _check(self):
        if not self.name.strip():
            raise ValueError("The name must contain text.")
        if self.project_ids and any(project_id < 1 for project_id in self.project_ids):
            raise ValueError("Project ids are positive integers.")
        return self


class ApiKeyResponse(BaseModel):
    id: int
    name: str
    prefix: str = Field(description="The start of the key, to recognize it.")
    scope: ApiKeyScopeEnum
    project_ids: Optional[List[int]] = Field(description="null = every project.")
    user_id: Optional[str] = Field(None, description="The user the key is bound to (null: "
                                                     "unbound).")
    created_at: datetime
    expires_at: Optional[datetime]
    last_used_at: Optional[datetime] = Field(description="Updated at most once a minute.")
    expired: bool


class CreatedApiKeyResponse(ApiKeyResponse):
    key: str = Field(description="The API key. It is shown only once: store it now.")


class ApiKeyListResponse(BaseModel):
    keys: List[ApiKeyResponse]
    total: int
    page: int
    page_size: int


class WhoAmIResponse(BaseModel):
    auth_enabled: bool
    kind: str = Field(description="api_key, admin_key (ADMIN_API_KEY) or anonymous "
                                  "(authentication is off).")
    scope: ApiKeyScopeEnum
    project_ids: Optional[List[int]] = Field(description="null = every project.")
    key_id: Optional[int] = None
    name: Optional[str] = None
    user_id: Optional[str] = Field(None, description="The user the key is bound to: requests "
                                                     "see only what this user may see.")
