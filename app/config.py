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
try:
    # Load .env early so app picks up DATABASE_URL, SECRET_KEY
    from dotenv import load_dotenv  # type: ignore
    load_dotenv()
except Exception:
    pass


def normalize_db_url(url: str) -> str:
    """
    Accept psql-friendly URLs (postgresql://...) by converting to the SQLAlchemy
    psycopg v3 driver URL (postgresql+psycopg://...). If a driver is already
    specified (e.g., postgresql+psycopg://), leave as-is.
    """
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


@dataclass(frozen=True)
class Settings:
    # Example: postgresql+psycopg://user:pass@localhost:5432/mdx
    database_url: str = normalize_db_url(
        os.getenv(
            "DATABASE_URL",
            # Default to local Unix socket by default to avoid GSS/role issues
            "postgresql:///mdx?host=/tmp",
        )
    )
    # Secret for signing session cookies (Starlette SessionMiddleware)
    secret_key: str = os.getenv("SECRET_KEY", "dev-insecure-change-me")
    # Whether to echo SQL in logs (useful during development)
    sql_echo: bool = os.getenv("SQL_ECHO", "false").lower() == "true"
    # Simple API key for ingest endpoints
    api_key: str = os.getenv("API_KEY", "dev-api-key")
    # Roots for file-based imports (server-side)
    multiqc_root: str = os.getenv("MULTIQC_ROOT", "MultiQC_data")
    qc_coverage_root: str = os.getenv("QC_COVERAGE_ROOT", "qc-coverage-data")
    # Samplesheets root for server-side samplesheet import via API
    samplesheets_root: str = os.getenv("SAMPLESHEETS_ROOT", "/data/samplesheets")
    # Illumina InterOp run folders root (mounted inside container)
    # Teaching note: this is where InterOp files (e.g., InterOp/, RunInfo.xml) live.
    # For local dev we often keep these under a project-relative "runs/" folder.
    interop_root: str = os.getenv("INTEROP_ROOT", "runs")

    # Background watcher for run completion
    # Teaching note: watcher checks for RTAComplete.txt in run folders and, when found,
    # triggers InterOp import and advances status to 'pipeline'.
    runs_watch_enabled: bool = os.getenv("RUNS_WATCH_ENABLED", "true").lower() == "true"
    runs_watch_root: str = os.getenv("RUNS_WATCH_ROOT", "runs")
    # Default lowered to 10s to ease local testing; set env to override in prod
    runs_watch_interval_seconds: int = int(os.getenv("RUNS_WATCH_INTERVAL_SECONDS", "10"))


def get_settings() -> Settings:
    return Settings()
