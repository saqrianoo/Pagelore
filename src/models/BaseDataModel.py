from typing import Any

from utils.config import get_settings, Settings


class BaseDataModel:

    def __init__(self, db_client: object):
        self.db_client = db_client
        self.app_settings = get_settings()

    @classmethod
    def strip_nul(cls, value: Any) -> Any:
        """Postgres text and JSONB reject the NUL character: drop it from
        every string in ``value`` (dicts and lists included)."""
        if isinstance(value, str):
            return value.replace("\x00", "") if "\x00" in value else value
        if isinstance(value, dict):
            return {cls.strip_nul(k): cls.strip_nul(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [cls.strip_nul(v) for v in value]
        return value
