import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import FrozenSet, List, Optional, Tuple

from starlette.concurrency import run_in_threadpool

from .BaseController import BaseController
from .ProjectController import ProjectNotFoundError
from models import ApiKeyModel, ProjectModel
from models.db_schemes import ApiKey
from models.access import check_user_id
from models.enums import ApiKeyScopeEnum

# Keys look like ``pl_`` + 43 URL-safe characters (256 random bits).
KEY_PREFIX = "pl_"
# Shown in key lists: ``pl_`` and the next 8 characters.
SHOWN_PREFIX_LENGTH = len(KEY_PREFIX) + 8
# ADMIN_API_KEY must be at least this long.
MIN_ADMIN_KEY_LENGTH = 32


def generate_key() -> str:
    return KEY_PREFIX + secrets.token_urlsafe(32)


def hash_key(key: str) -> str:
    """SHA-256 is enough for random 256-bit keys (unlike passwords, they
    can't be guessed from a word list), and fast to check on every request."""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


class ApiKeyNotFoundError(LookupError):
    def __init__(self, key_id: int):
        super().__init__(f"API key {key_id} does not exist.")


class AuthSetupError(RuntimeError):
    """Authentication is on but no one could ever use the admin endpoints."""


@dataclass(frozen=True)
class Principal:
    """Who is calling: an API key, the ADMIN_API_KEY, or anyone (auth off)."""

    scope: ApiKeyScopeEnum
    # The projects it may use; None = every project.
    project_ids: Optional[FrozenSet[int]] = None
    # ``api_key`` | ``admin_key`` (ADMIN_API_KEY) | ``anonymous`` (auth off)
    kind: str = "api_key"
    key_id: Optional[int] = None
    name: Optional[str] = None
    # A key bound to a user sees only the documents that user may see.
    user_id: Optional[str] = None

    def allows(self, scope: ApiKeyScopeEnum) -> bool:
        return self.scope.allows(scope)

    def can_use_project(self, project_id: int) -> bool:
        return self.project_ids is None or project_id in self.project_ids

    @property
    def all_projects(self) -> bool:
        return self.project_ids is None


ANONYMOUS = Principal(scope=ApiKeyScopeEnum.ADMIN, kind="anonymous")
ADMIN_KEY = Principal(scope=ApiKeyScopeEnum.ADMIN, kind="admin_key", name="ADMIN_API_KEY")


class AuthController(BaseController):
    """API keys: create, list, delete, and check the key of a request."""

    def __init__(self, api_key_model: ApiKeyModel, project_model: ProjectModel):
        super().__init__()
        self.api_key_model = api_key_model
        self.project_model = project_model

    # ------------------------- async API -------------------------

    async def create_key(self, name: str, scope: ApiKeyScopeEnum,
                         project_ids: Optional[List[int]] = None,
                         expires_in_days: Optional[int] = None,
                         user_id: Optional[str] = None) -> Tuple[ApiKey, str]:
        """The new key's record and the key itself (shown only now)."""
        return await run_in_threadpool(self._create_key, name, scope, project_ids,
                                       expires_in_days, user_id)

    async def list_keys(self, page: int, page_size: int) -> Tuple[List[ApiKey], int]:
        return await run_in_threadpool(self.api_key_model.list_keys, page, page_size)

    async def get_key(self, key_id: int) -> ApiKey:
        return await run_in_threadpool(self._get_key, key_id)

    async def delete_key(self, key_id: int) -> None:
        await run_in_threadpool(self._delete_key, key_id)

    # ------------------------- sync implementation -------------------------

    def _create_key(self, name: str, scope: ApiKeyScopeEnum, project_ids: Optional[List[int]],
                    expires_in_days: Optional[int],
                    user_id: Optional[str] = None) -> Tuple[ApiKey, str]:
        scope = ApiKeyScopeEnum(scope)
        if user_id is not None:
            user_id = check_user_id(user_id)
            if scope is not ApiKeyScopeEnum.READ:
                raise ValueError("Only read keys can be bound to a user: a bound key is what "
                                 "an end-user app searches with, and writing (or changing "
                                 "access) is for unbound keys.")
        if project_ids:
            if scope is ApiKeyScopeEnum.ADMIN:
                raise ValueError("An admin key can't be limited to projects: admin keys "
                                 "manage keys and the raw vector DB API for every project.")
            missing = self.project_model.missing_project_ids(project_ids)
            if missing:
                raise ProjectNotFoundError(missing[0])
        expires_at = now_utc() + timedelta(days=expires_in_days) if expires_in_days else None
        key = generate_key()
        record = self.api_key_model.create_key(
            name=name, key_prefix=key[:SHOWN_PREFIX_LENGTH], key_hash=hash_key(key),
            scope=scope, project_ids=project_ids or None, expires_at=expires_at,
            user_id=user_id)
        return record, key

    def _get_key(self, key_id: int) -> ApiKey:
        record = self.api_key_model.get_key(key_id)
        if record is None:
            raise ApiKeyNotFoundError(key_id)
        return record

    def _delete_key(self, key_id: int) -> None:
        if not self.api_key_model.delete_key(key_id):
            raise ApiKeyNotFoundError(key_id)

    def authenticate(self, key: str, admin_key: Optional[str]) -> Optional[Principal]:
        """The principal of ``key``, or None when it is unknown or expired.
        Synchronous: the auth dependency runs in the threadpool."""
        if admin_key and hmac.compare_digest(hash_key(key), hash_key(admin_key)):
            return ADMIN_KEY
        record = self.api_key_model.find_active_key(hash_key(key), now_utc())
        if record is None:
            return None
        return Principal(
            scope=ApiKeyScopeEnum(record.scope),
            project_ids=frozenset(record.project_ids) if record.project_ids else None,
            kind="api_key", key_id=record.id, name=record.name, user_id=record.user_id)

    def check_setup(self, admin_key: Optional[str]) -> str:
        """At startup, with AUTH_ENABLED: make sure an admin can get in.
        Returns how (for the log); raises ``AuthSetupError`` otherwise."""
        if admin_key:
            if len(admin_key) < MIN_ADMIN_KEY_LENGTH:
                raise AuthSetupError(
                    f"ADMIN_API_KEY must be at least {MIN_ADMIN_KEY_LENGTH} characters. "
                    "Generate one with: python -c \"import secrets; "
                    "print('pl_' + secrets.token_urlsafe(32))\"")
            return "ADMIN_API_KEY"
        admins = self.api_key_model.count_active_admin_keys(now_utc())
        if not admins:
            raise AuthSetupError(
                "AUTH_ENABLED is true but there is no way in: set ADMIN_API_KEY (to create "
                "the first keys), or create an admin key before turning authentication on.")
        return f"{admins} admin key(s)"
