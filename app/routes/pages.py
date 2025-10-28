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

