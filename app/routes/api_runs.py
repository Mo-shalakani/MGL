from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from typing import Optional
from sqlalchemy import text
from sqlalchemy.orm import Session

from ..db import get_db
from ..config import get_settings


router = APIRouter(prefix="/api/runs", tags=["runs"])


def _require_api_key(x_api_key: Optional[str]) -> None:
    settings = get_settings()
    expected = getattr(settings, "api_key", None) or "dev-api-key"
    if x_api_key != expected:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid API key")


@router.get("")
def list_runs(
    q: Optional[str] = Query(None, description="Search by run_name contains"),
    pool_code: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    x_api_key: Optional[str] = Header(None),
):
    """List runs with optional filters; returns id + run_name (folder id).

    Filters:
      - q: substring match on run_name (case-insensitive)
      - pool_code: restrict to a pool
    """
    _require_api_key(x_api_key)

    where = ["1=1"]
    params: dict = {"limit": limit, "offset": offset}
    if q:
        where.append("r.run_name ILIKE :q")
        params["q"] = f"%{q}%"
    if pool_code:
        where.append("p.pool_code = :pool")
        params["pool"] = pool_code

    sql = f"""
        SELECT r.id, r.run_name, p.pool_code, r.set_up_date
        FROM mdx.runs r
        LEFT JOIN mdx.pools p ON p.id = r.pool_id
        WHERE {' AND '.join(where)}
        ORDER BY r.run_name DESC
        LIMIT :limit OFFSET :offset
    """
    rows = db.execute(text(sql), params)
    return [dict(r._mapping) for r in rows]


@router.get("/{run_name}")
def get_run_id(
    run_name: str,
    db: Session = Depends(get_db),
    x_api_key: Optional[str] = Header(None),
):
    """Resolve a run_name (run folder id) to its numeric id."""
    _require_api_key(x_api_key)
    row = db.execute(text("SELECT id, run_name FROM mdx.runs WHERE run_name=:r"), {"r": run_name}).mappings().first()
    if not row:
        raise HTTPException(status_code=404, detail="Run not found")
    return dict(row)

