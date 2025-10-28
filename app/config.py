"""
App configuration

Teaching note:
- Keep configuration simple and explicit to start.
- We read from environment variables with sensible defaults for local dev.
- In larger projects, consider pydantic-settings for validation and .env loading.
"""
from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    # Example: postgresql+psycopg://user:pass@localhost:5432/mdx
    database_url: str = os.getenv(
        "DATABASE_URL",
        "postgresql+psycopg://postgres:postgres@localhost:5432/mdx",
    )
    # Secret for signing session cookies (Starlette SessionMiddleware)
    secret_key: str = os.getenv("SECRET_KEY", "dev-insecure-change-me")
    # Whether to echo SQL in logs (useful during development)
    sql_echo: bool = os.getenv("SQL_ECHO", "false").lower() == "true"


def get_settings() -> Settings:
    return Settings()

