"""API keys: the check every request goes through, and the endpoints that
manage keys.

Every router except the health check depends on ``Authorize``. The scope an
endpoint needs is ``read`` for GET and ``write`` for other methods, unless
the endpoint is marked with ``@access(...)`` or its router asks for more
(``Authorize(ApiKeyScopeEnum.ADMIN)``). A key limited to projects can only
use paths with one of its ``project_id``s, and endpoints that check it
themselves (``POST /retrieve``, ``GET/POST /projects``).
"""
import logging
from datetime import datetime, timezone
from typing import Annotated, Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, status
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer

from controllers import ANONYMOUS, AuthController, Principal
from models.enums import ApiKeyScopeEnum
from utils import metrics
from utils.config import get_settings
from .dependencies import get_auth_controller
from .errors import ingestion_http_errors
from .schemas.auth import (ApiKeyListResponse, ApiKeyResponse, CreateApiKeyRequest,
                           CreatedApiKeyResponse, WhoAmIResponse)

READ_METHODS = {"GET", "HEAD", "OPTIONS"}

bearer_scheme = HTTPBearer(auto_error=False, scheme_name="Bearer",
                           description="`Authorization: Bearer <API key>`")
api_key_scheme = APIKeyHeader(name="X-API-Key", auto_error=False, scheme_name="APIKey",
                              description="`X-API-Key: <API key>`")


def access(scope: ApiKeyScopeEnum):
    """Mark an endpoint with the scope it needs, instead of the default for
    its method (e.g. a POST that only reads). Put it under the route
    decorator."""
    def mark(endpoint):
        endpoint.__pagelore_scope__ = ApiKeyScopeEnum(scope)
        return endpoint
    return mark


def required_scope(request: Request, minimum: ApiKeyScopeEnum) -> ApiKeyScopeEnum:
    endpoint = request.scope.get("endpoint")
    scope = getattr(endpoint, "__pagelore_scope__", None)
    if scope is None:
        scope = ApiKeyScopeEnum.READ if request.method in READ_METHODS else ApiKeyScopeEnum.WRITE
    return scope if scope.level >= minimum.level else minimum


auth_logger = logging.getLogger("pagelore.auth")


def auth_failed(reason: str, principal: Optional[Principal] = None) -> None:
    """Count (pagelore_auth_failures_total) and log a refused request; the
    key itself is never logged, only its id once known."""
    metrics.AUTH_FAILURES.labels(reason=reason).inc()
    extra = {"auth_failure": reason}
    if principal is not None:
        extra.update(api_key_id=principal.key_id, user_id=principal.user_id)
    auth_logger.info(f"Request refused: {reason}", extra=extra)


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=detail,
                         headers={"WWW-Authenticate": "Bearer"})


class Authorize:
    """The dependency every router has: checks the request's API key (when
    AUTH_ENABLED), its scope and its projects, and keeps the caller in
    ``request.state.principal``. Synchronous (it may query Postgres), so
    FastAPI runs it in the threadpool."""

    def __init__(self, minimum: ApiKeyScopeEnum = ApiKeyScopeEnum.READ):
        self.minimum = ApiKeyScopeEnum(minimum)

    def __call__(self, request: Request,
                 bearer: Annotated[Optional[HTTPAuthorizationCredentials],
                                   Depends(bearer_scheme)] = None,
                 api_key: Annotated[Optional[str], Depends(api_key_scheme)] = None) -> Principal:
        settings = get_settings()
        if not settings.AUTH_ENABLED:
            request.state.principal = ANONYMOUS
            return ANONYMOUS

        key = (api_key or (bearer.credentials if bearer else "") or "").strip()
        if not key:
            auth_failed("missing_key")
            raise _unauthorized("An API key is required: send `Authorization: Bearer <key>` "
                                "or `X-API-Key: <key>`.")
        principal = get_auth_controller(request).authenticate(key, settings.ADMIN_API_KEY)
        if principal is None:
            auth_failed("invalid_key")
            raise _unauthorized("Invalid or expired API key.")

        required = required_scope(request, self.minimum)
        if not principal.allows(required):
            auth_failed("insufficient_scope", principal)
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"This key has the '{principal.scope.value}' scope; this endpoint "
                       f"needs '{required.value}'.")

        project_id = request.path_params.get("project_id")
        if project_id is not None and str(project_id).isdigit():
            check_project_access(principal, [int(project_id)])

        request.state.principal = principal
        return principal


def check_project_access(principal: Principal, project_ids) -> None:
    """403 unless the caller may use every project in ``project_ids``."""
    denied = sorted(p for p in set(project_ids) if not principal.can_use_project(p))
    if denied:
        auth_failed("project_denied", principal)
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"This key can't use project{'s' if len(denied) > 1 else ''} "
                   f"{', '.join(map(str, denied))}.")


def get_principal(request: Request) -> Principal:
    """The caller, as checked by the router's ``Authorize``."""
    principal = getattr(request.state, "principal", None)
    if principal is None:
        raise RuntimeError("This route has no Authorize dependency.")
    return principal


CurrentPrincipal = Annotated[Principal, Depends(get_principal)]


def deny_user_keys(principal: CurrentPrincipal) -> None:
    """403 for keys bound to a user, on routes that can't hide the
    documents that user may not see (e.g. jobs, whose results name files)."""
    if principal.user_id is not None:
        auth_failed("user_key_denied", principal)
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="This key is bound to a user; it can't use this endpoint.")


# ------------------------- endpoints -------------------------

auth_router = APIRouter(
    prefix="/api/v1/auth",
    tags=["api_v1", "auth"],
    dependencies=[Depends(Authorize())],
)

Controller = Annotated[AuthController, Depends(get_auth_controller)]
KeyId = Annotated[int, Path(ge=1)]

KEY_NOT_FOUND = {404: {"description": "API key not found."}}


@auth_router.get("/me", response_model=WhoAmIResponse)
async def who_am_i(principal: CurrentPrincipal):
    """The key this request was made with: its scope and projects."""
    return {
        "auth_enabled": get_settings().AUTH_ENABLED,
        "kind": principal.kind,
        "scope": principal.scope,
        "project_ids": sorted(principal.project_ids) if principal.project_ids else None,
        "key_id": principal.key_id,
        "name": principal.name,
        "user_id": principal.user_id,
    }


def _key_dict(record) -> dict:
    return record.to_dict(now=datetime.now(timezone.utc))


@auth_router.post("/keys", response_model=CreatedApiKeyResponse,
                  status_code=status.HTTP_201_CREATED,
                  responses={404: {"description": "One of the projects does not exist."}})
@access(ApiKeyScopeEnum.ADMIN)
async def create_key(request: CreateApiKeyRequest, controller: Controller):
    """Create an API key. The response holds the key itself, **shown only
    this once**: only its hash is stored."""
    with ingestion_http_errors("Create API key"):
        record, key = await controller.create_key(
            name=request.name.strip(), scope=request.scope, project_ids=request.project_ids,
            expires_in_days=request.expires_in_days, user_id=request.user_id)
    return {**_key_dict(record), "key": key}


@auth_router.get("/keys", response_model=ApiKeyListResponse)
@access(ApiKeyScopeEnum.ADMIN)
async def list_keys(controller: Controller, page: Annotated[int, Query(ge=1)] = 1,
                    page_size: Annotated[int, Query(ge=1, le=200)] = 50):
    """The API keys, newest first (without the keys themselves)."""
    with ingestion_http_errors("List API keys"):
        records, total = await controller.list_keys(page, page_size)
    return {"keys": [_key_dict(r) for r in records], "total": total,
            "page": page, "page_size": page_size}


@auth_router.get("/keys/{key_id}", response_model=ApiKeyResponse, responses=KEY_NOT_FOUND)
@access(ApiKeyScopeEnum.ADMIN)
async def get_key(key_id: KeyId, controller: Controller):
    with ingestion_http_errors("Get API key"):
        record = await controller.get_key(key_id)
    return _key_dict(record)


@auth_router.delete("/keys/{key_id}", status_code=status.HTTP_204_NO_CONTENT,
                    responses=KEY_NOT_FOUND)
@access(ApiKeyScopeEnum.ADMIN)
async def delete_key(key_id: KeyId, controller: Controller):
    """Delete (revoke) an API key: requests made with it fail from now on."""
    with ingestion_http_errors("Delete API key"):
        await controller.delete_key(key_id)
