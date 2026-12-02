from datetime import datetime, timedelta
from typing import List, Optional, Tuple

from sqlalchemy import delete, func, or_, select

from .BaseDataModel import BaseDataModel
from .db_schemes import ApiKey
from .enums import ApiKeyScopeEnum

# ``last_used_at`` is written at most this often per key, so checking a key
# is not a write on every request.
LAST_USED_RESOLUTION = timedelta(minutes=1)


class ApiKeyModel(BaseDataModel):
    """API keys, stored as SHA-256 hashes. Synchronous; controllers and the
    auth dependency call it from the threadpool."""

    def __init__(self, db_client: object):
        super().__init__(db_client=db_client)
        self.db_client = db_client

    @classmethod
    def create_instance(cls, db_client: object):
        instance = cls(db_client)
        return instance

    def create_key(self, name: str, key_prefix: str, key_hash: str, scope: ApiKeyScopeEnum,
                   project_ids: Optional[List[int]] = None,
                   expires_at: Optional[datetime] = None,
                   user_id: Optional[str] = None) -> ApiKey:
        with self.db_client() as session:
            with session.begin():
                record = ApiKey(
                    name=self.strip_nul(name),
                    key_prefix=key_prefix,
                    key_hash=key_hash,
                    scope=ApiKeyScopeEnum(scope).value,
                    project_ids=sorted(set(project_ids)) if project_ids else None,
                    expires_at=expires_at,
                    user_id=user_id,
                )
                session.add(record)
            session.refresh(record)
        return record

    def get_key(self, key_id: int) -> Optional[ApiKey]:
        with self.db_client() as session:
            return session.get(ApiKey, key_id)

    def list_keys(self, page: int = 1, page_size: int = 50) -> Tuple[List[ApiKey], int]:
        """One page of keys, newest first, and the total count."""
        with self.db_client() as session:
            total = session.execute(select(func.count()).select_from(ApiKey)).scalar_one()
            keys = session.execute(
                select(ApiKey).order_by(ApiKey.id.desc())
                .offset((page - 1) * page_size).limit(page_size)
            ).scalars().all()
        return list(keys), total

    def delete_key(self, key_id: int) -> bool:
        with self.db_client() as session:
            with session.begin():
                result = session.execute(delete(ApiKey).where(ApiKey.id == key_id))
        return result.rowcount > 0

    def find_active_key(self, key_hash: str, now: datetime) -> Optional[ApiKey]:
        """The unexpired key with this hash, its ``last_used_at`` refreshed
        if it is older than a minute."""
        with self.db_client() as session:
            with session.begin():
                record = session.execute(
                    select(ApiKey).where(ApiKey.key_hash == key_hash,
                                         or_(ApiKey.expires_at.is_(None),
                                             ApiKey.expires_at > now))
                ).scalar_one_or_none()
                if record is not None and (record.last_used_at is None or
                                           now - record.last_used_at >= LAST_USED_RESOLUTION):
                    record.last_used_at = now  # written on commit
        return record

    def count_active_admin_keys(self, now: datetime) -> int:
        with self.db_client() as session:
            return session.execute(
                select(func.count()).select_from(ApiKey).where(
                    ApiKey.scope == ApiKeyScopeEnum.ADMIN.value,
                    or_(ApiKey.expires_at.is_(None), ApiKey.expires_at > now))
            ).scalar_one()
