from __future__ import annotations

"""
FastAPI application entrypoint.

Teaching note:
- We wire SessionMiddleware for cookie-signed sessions and include our routers.
- CSRF is enforced per-route using dependencies; unsafe routes should check tokens.
- Later, add exception handlers, logging middleware, and static file mounting.
"""

from fastapi import FastAPI
import logging
import os
import sys
from starlette.middleware.sessions import SessionMiddleware
from starlette.staticfiles import StaticFiles

from .config import get_settings
from .routes import auth as auth_routes
from .routes import pages as pages_routes
from .routes import api_multiqc
from .routes import api_import
from .routes import api_pools
from .routes import api_vpanels
from .routes import api_runs
from .routes import api_panels
from .services.runs_watcher import start_runs_watcher, stop_runs_watcher
from .services.pipeline_watcher import start_pipeline_watcher, stop_pipeline_watcher
from .services.sample_watcher import start_sample_watcher, stop_sample_watcher
from .security.api_key import validate_api_key_settings_or_raise


settings = get_settings()

app = FastAPI(
    title="MarsGenLab",
    root_path=settings.root_path,
)

# Basic logging for our package namespace so background watchers are visible in container logs.
# Teaching note:
# - Gunicorn/Uvicorn handle their own access/error logs, but plain Python loggers default to WARNING.
# - We attach a StreamHandler to the 'app' logger so children like 'app.services.*' propagate here.
_log_level = os.getenv("APP_LOG_LEVEL", "INFO").upper()
_lvl = getattr(logging, _log_level, logging.INFO)
_pkg_logger = logging.getLogger("app")
if not _pkg_logger.handlers:
    _pkg_logger.setLevel(_lvl)
    _handler = logging.StreamHandler(sys.stdout)
    _handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    _pkg_logger.addHandler(_handler)

# Cookie-based signed sessions (client-side storage)
app.add_middleware(SessionMiddleware, secret_key=settings.secret_key, same_site="lax")

# Routers
app.include_router(auth_routes.router)
app.include_router(pages_routes.router)
app.include_router(api_multiqc.router)
app.include_router(api_import.router)
app.include_router(api_pools.router)
app.include_router(api_runs.router)
app.include_router(api_vpanels.router)
app.include_router(api_panels.router)

# Static files (CSS, images)
app.mount("/static", StaticFiles(directory="static"), name="static")


@app.get("/healthz")
def healthcheck():
    return {"ok": True}


@app.on_event("startup")
async def _on_startup():
    # Teaching note: kick off background watchers and other async initializers here.
    # Log versions of key scientific libs to aid debugging binary compat issues
    log = logging.getLogger("marsgen.app")
    validate_api_key_settings_or_raise(settings)
    try:
        import numpy as _np  # type: ignore
        log.info("numpy version: %s", getattr(_np, "__version__", "unknown"))
    except Exception as e:
        log.exception("numpy import/version failed: %s", e)
    try:
        import pandas as _pd  # type: ignore
        log.info("pandas version: %s", getattr(_pd, "__version__", "unknown"))
    except Exception as e:
        log.exception("pandas import/version failed: %s", e)
    try:
        import interop as _interop  # type: ignore
        ver = getattr(_interop, "__version__", None)
        log.info("interop version: %s", ver if ver is not None else "unknown")
    except Exception as e:
        # Do not block startup; watcher will also report import errors
        log.exception("interop import/version failed: %s", e)
    await start_runs_watcher(app)
    await start_sample_watcher(app)
    await start_pipeline_watcher(app)


@app.on_event("shutdown")
async def _on_shutdown():
    await stop_runs_watcher(app)
    await stop_sample_watcher(app)
    await stop_pipeline_watcher(app)
