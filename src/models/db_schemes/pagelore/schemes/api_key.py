from .pagelore_base import SQLAlchemyBase
from sqlalchemy import Column, Integer, DateTime, func, String
from sqlalchemy.dialects.postgresql import ARRAY


class ApiKey(SQLAlchemyBase):
    """An API key. Only its SHA-256 hash is stored: the key itself is shown
    once, when it is created."""

    __tablename__ = "api_keys"

    id = Column(Integer, primary_key=True, autoincrement=True, nullable=False)

    name = Column(String(128), nullable=False)
    # The start of the key (``pl_`` and 8 characters), to recognize it in lists.
    key_prefix = Column(String(16), nullable=False)
    key_hash = Column(String(64), nullable=False, unique=True)
    # read | write | admin (ApiKeyScopeEnum)
    scope = Column(String(16), nullable=False)
    # The projects the key may use; NULL = every project.
    project_ids = Column(ARRAY(Integer), nullable=True)
    # A read key bound to one user: every request made with it sees only
    # what that user (and the user's stored groups) may see. NULL = unbound.
    user_id = Column(String(256), nullable=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    # NULL = never expires.
    expires_at = Column(DateTime(timezone=True), nullable=True)
    # Updated at most once a minute.
    last_used_at = Column(DateTime(timezone=True), nullable=True)

    def is_expired(self, now) -> bool:
        return self.expires_at is not None and self.expires_at <= now

    def to_dict(self, now=None) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "prefix": self.key_prefix,
            "scope": self.scope,
            "project_ids": self.project_ids,
            "user_id": self.user_id,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "last_used_at": self.last_used_at,
            "expired": self.is_expired(now) if now is not None else False,
        }
