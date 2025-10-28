from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy import text
from sqlalchemy.orm import Session

from ..db import get_db
from ..security.auth import require_auth
from ..templates import templates


router = APIRouter(tags=["pages"])


@router.get("/")
def home(request: Request, user = Depends(require_auth), db: Session = Depends(get_db)):
    # Minimal landing page: pools summary view.
    rows = db.execute(text("SELECT * FROM v_pool_summary ORDER BY pool_code LIMIT 50"))
    pools = [dict(r._mapping) for r in rows]
    return templates.TemplateResponse("home.html", {"request": request, "user": user, "pools": pools})


@router.get("/pools/{pool_id}")
def pool_detail(pool_id: int, request: Request, user = Depends(require_auth), db: Session = Depends(get_db)):
    # Fetch pool metadata
    pool_row = db.execute(
        text("SELECT id, pool_code, name FROM pools WHERE id = :pid"),
        {"pid": pool_id},
    ).mappings().first()
    if not pool_row:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="Pool not found")

    # Fetch samples for this pool
    rows = db.execute(
        text(
            """
            SELECT *
            FROM v_pool_samples
            WHERE pool_id = :pid
            ORDER BY updated_at DESC
            LIMIT 200
            """
        ),
        {"pid": pool_id},
    )
    samples = [dict(r._mapping) for r in rows]

    return templates.TemplateResponse(
        "pool_detail.html",
        {"request": request, "user": user, "pool": dict(pool_row), "samples": samples},
    )
