from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Settings:
    app_name: str
    app_env: str
    log_level: str
    database_url: str


def get_settings() -> Settings:
    return Settings(
        app_name=os.environ.get("APP_NAME", "firm-payments"),
        app_env=os.environ.get("APP_ENV", "development"),
        log_level=os.environ.get("LOG_LEVEL", "INFO"),
        database_url=os.environ.get("DATABASE_URL", ""),
    )
