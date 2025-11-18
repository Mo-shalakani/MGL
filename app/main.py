from __future__ import annotations

"""
FastAPI application entrypoint.

Teaching note:
- We wire SessionMiddleware for cookie-signed sessions and include our routers.
- CSRF is enforced per-route using dependencies; unsafe routes should check tokens.
- Later, add exception handlers, logging middleware, and static file mounting.
"""

from fastapi import FastAPI
from starlette.middleware.sessions import SessionMiddleware
from starlette.staticfiles import StaticFiles

from .config import get_settings
from .routes import auth as auth_routes
from .routes import pages as pages_routes
from .routes import api_multiqc
from .routes import api_import
from .routes import api_pools
from .routes import api_runs


settings = get_settings()

app = FastAPI(title="MarsGenLab")

# Cookie-based signed sessions (client-side storage)
app.add_middleware(SessionMiddleware, secret_key=settings.secret_key, same_site="lax")

# Routers
app.include_router(auth_routes.router)
app.include_router(pages_routes.router)
app.include_router(api_multiqc.router)
app.include_router(api_import.router)
app.include_router(api_pools.router)
app.include_router(api_runs.router)

# Static files (CSS, images)
app.mount("/static", StaticFiles(directory="static"), name="static")


@app.get("/healthz")
def healthcheck():
    return {"ok": True}
