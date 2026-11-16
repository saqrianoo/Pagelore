from pydantic_settings import BaseSettings, SettingsConfigDict
from typing import List

class Settings(BaseSettings):
    # ========================= App Config =========================
    APP_NAME: str
    APP_VERSION: str

    model_config = SettingsConfigDict(
        env_file=".env", 
        env_file_encoding="utf-8",
        case_sensitive=True
    )


def get_settings() -> Settings:
    return Settings()