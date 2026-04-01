from __future__ import annotations

import os
import sys
from collections.abc import Generator
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker
from starlette.middleware.sessions import SessionMiddleware
from starlette.staticfiles import StaticFiles

# Keep integration API-key auth deterministic when env is not supplied externally.
os.environ.setdefault("API_KEY", "integration-test-api-key")

from app.routes import auth as auth_routes
from app.routes import api_runs as api_runs_routes

# Optional dependency shim:
# api_pools imports remote_runner, which imports paramiko at module import time.
# Integration tests here do not require real SSH, so provide a lightweight stub if absent.
if "paramiko" not in sys.modules:
    sys.modules["paramiko"] = SimpleNamespace()

from app.routes import api_pools as api_pools_routes


def _integration_enabled() -> bool:
    return os.getenv("RUN_INTEGRATION", "").strip() == "1"


@pytest.fixture(scope="session")
def integration_db_url() -> str:
    if not _integration_enabled():
        pytest.skip("Integration tests disabled. Set RUN_INTEGRATION=1 to enable.")
    url = os.getenv("INTEGRATION_DATABASE_URL", "").strip()
    if not url:
        pytest.skip("INTEGRATION_DATABASE_URL is required for integration tests.")
    return url


@pytest.fixture(scope="session")
def integration_engine(integration_db_url: str):
    engine = create_engine(
        integration_db_url,
        pool_pre_ping=True,
        connect_args={"options": "-c search_path=mdx,public"},
    )
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        yield engine
    finally:
        engine.dispose()


@pytest.fixture(scope="session")
def integration_sessionmaker(integration_engine):
    return sessionmaker(bind=integration_engine, class_=Session, autoflush=False, autocommit=False)


@pytest.fixture()
def db_session(integration_sessionmaker) -> Generator[Session, None, None]:
    db = integration_sessionmaker()
    try:
        db.execute(text("SET search_path TO mdx, public;"))
        yield db
    finally:
        db.close()


@pytest.fixture()
def integration_app(integration_sessionmaker) -> FastAPI:
    app = FastAPI()
    app.add_middleware(SessionMiddleware, secret_key="integration-test-secret")
    app.mount("/static", StaticFiles(directory="static"), name="static")
    app.include_router(auth_routes.router)
    app.include_router(api_runs_routes.router)
    app.include_router(api_pools_routes.router)

    @app.get("/", name="home")
    def _home():
        return {"ok": True}

    def _get_db() -> Generator[Session, None, None]:
        db = integration_sessionmaker()
        try:
            db.execute(text("SET search_path TO mdx, public;"))
            yield db
        finally:
            db.close()

    app.dependency_overrides[auth_routes.get_db] = _get_db
    app.dependency_overrides[api_runs_routes.get_db] = _get_db
    app.dependency_overrides[api_pools_routes.get_db] = _get_db
    return app


@pytest.fixture()
def integration_client(integration_app: FastAPI) -> Generator[TestClient, None, None]:
    with TestClient(integration_app) as client:
        yield client
