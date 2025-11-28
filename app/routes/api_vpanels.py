from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException, status
from typing import Optional
from sqlalchemy import text
from sqlalchemy.orm import Session

from ..db import get_db
from ..config import get_settings


router = APIRouter(prefix="/api/vpanels", tags=["vpanels"])


def _require_api_key(x_api_key: Optional[str]) -> None:
    settings = get_settings()
    expected = getattr(settings, "api_key", None) or "dev-api-key"
    if x_api_key != expected:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid API key")


@router.get("")
def list_vpanels(
    db: Session = Depends(get_db),
    x_api_key: Optional[str] = Header(None),
    active: Optional[bool] = None,
):
    _require_api_key(x_api_key)
    where = []
    params = {}
    if active is not None:
        where.append("v.active = :active")
        params["active"] = active
    wsql = (" WHERE " + " AND ".join(where)) if where else ""
    rows = db.execute(
        text(
            f"""
            SELECT v.id, v.code, COALESCE(v.name, v.code) AS name, v.vaf, v.active,
                   COALESCE(array_agg(g.gene ORDER BY g.gene) FILTER (WHERE g.id IS NOT NULL), '{{}}') AS genes,
                   v.updated_at
            FROM mdx.vpanels v
            LEFT JOIN mdx.vpanel_genes g ON g.vpanel_id = v.id
            {wsql}
            GROUP BY v.id
            ORDER BY v.active DESC, v.code
            LIMIT 500
            """
        ),
        params,
    ).mappings().all()
    return [dict(r) for r in rows]


@router.get("/{code}")
def get_vpanel(code: str, db: Session = Depends(get_db), x_api_key: Optional[str] = Header(None)):
    _require_api_key(x_api_key)
    row = db.execute(
        text(
            """
            SELECT v.id, v.code, COALESCE(v.name, v.code) AS name, v.vaf, v.active,
                   COALESCE(array_agg(g.gene ORDER BY g.gene) FILTER (WHERE g.id IS NOT NULL), '{}') AS genes,
                   v.updated_at
            FROM mdx.vpanels v
            LEFT JOIN mdx.vpanel_genes g ON g.vpanel_id = v.id
            WHERE v.code = :code
            GROUP BY v.id
            LIMIT 1
            """
        ),
        {"code": code},
    ).mappings().first()
    if not row:
        raise HTTPException(status_code=404, detail="VPanel not found")
    return dict(row)

