from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException, status
from typing import Optional
from sqlalchemy import text
from sqlalchemy.orm import Session

from ..db import get_db
from ..config import get_settings
from pydantic import BaseModel, Field
import re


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
            SELECT v.id, v.code, COALESCE(v.name, v.code) AS name, v.version, v.vaf, v.active,
                   v.genes, v.allowed_panels,
                   v.updated_at
            FROM mdx.vpanels v
            {wsql}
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
            SELECT v.id, v.code, COALESCE(v.name, v.code) AS name, v.version, v.vaf, v.active,
                   v.genes, v.allowed_panels,
                   v.updated_at
            FROM mdx.vpanels v
            WHERE v.code = :code
            LIMIT 1
            """
        ),
        {"code": code},
    ).mappings().first()
    if not row:
        raise HTTPException(status_code=404, detail="VPanel not found")
    return dict(row)


class VPanelCreate(BaseModel):
    code: str
    name: Optional[str] = None
    vaf: float = Field(ge=0.0, le=1.0)
    active: Optional[bool] = True
    genes: list[str]
    allowed_panels: Optional[list[str]] = None


@router.post("")
def create_vpanel(
    body: VPanelCreate,
    db: Session = Depends(get_db),
    x_api_key: Optional[str] = Header(None),
):
    _require_api_key(x_api_key)

    code = (body.code or "").strip()
    if not code:
        raise HTTPException(status_code=422, detail="code is required")
    raw_name = (body.name or "").strip() or None
    vaf = float(body.vaf)
    active = bool(body.active) if body.active is not None else True

    # Normalize genes: uppercase, simple pattern, dedupe
    if not body.genes:
        raise HTTPException(status_code=422, detail="genes list cannot be empty")
    norm_genes: list[str] = []
    seen = set()
    for g in body.genes:
        gg = (g or "").strip().upper()
        if not gg:
            continue
        if not re.fullmatch(r"[A-Z0-9_.-]+", gg):
            raise HTTPException(status_code=422, detail=f"invalid gene symbol: {g}")
        if gg not in seen:
            seen.add(gg)
            norm_genes.append(gg)
    if not norm_genes:
        raise HTTPException(status_code=422, detail="no valid genes after normalization")

    exists = db.execute(text("SELECT 1 FROM mdx.vpanels WHERE code=:c"), {"c": code}).scalar()
    if exists:
        raise HTTPException(status_code=409, detail="vpanel code already exists")

    # Normalize allowed_panels up-front (optional)
    aps: list[str] = []
    if body.allowed_panels is not None:
        allowed_map = {"rmh200solid": "RMH200Solid", "rmh200": "RMH200Solid", "haemonc": "Haemonc"}
        for ap in body.allowed_panels:
            key = (ap or "").strip().lower()
            if key not in allowed_map:
                raise HTTPException(status_code=422, detail=f"invalid allowed_panels entry: {ap}")
            canon = allowed_map[key]
            if canon not in aps:
                aps.append(canon)

    # Derive version and base name
    import re as _re
    base_name = raw_name or code
    version = None
    m = _re.search(r"(?i)\s*v\s*([0-9]+(?:\.[0-9]+)?)\s*$", base_name or "")
    if m:
        version = m.group(1)
        base_name = _re.sub(r"(?i)\s*v\s*[0-9]+(?:\.[0-9]+)?\s*$", "", base_name).strip()
    # Auto-increment version if none supplied and same base name exists
    if not version and base_name:
        vers = [r[0] for r in db.execute(text("SELECT version FROM mdx.vpanels WHERE name=:n"), {"n": base_name}).all()]
        if vers:
            def _to_major(v: str) -> int:
                try:
                    return int(float(v))
                except Exception:
                    return 0
            max_major = max([_to_major(v[0] if isinstance(v, (list, tuple)) else v) for v in vers])
            version = f"{max_major + 1}.0"
        else:
            version = "1.0"
    version = version or "1.0"

    # Insert row atomically with genes and allowed_panels to satisfy CHECK constraints
    vp_id = db.execute(
        text(
            """
            INSERT INTO mdx.vpanels (code, name, version, vaf, active, genes, allowed_panels)
            VALUES (:code, :name, :version, :vaf, :active, :genes, :allowed_panels)
            RETURNING id
            """
        ),
        {"code": code, "name": base_name, "version": version, "vaf": vaf, "active": active, "genes": norm_genes, "allowed_panels": aps},
    ).scalar_one()

    # Optional audit log (mirrors page route approach)
    try:
        import json as _json
        det = _json.dumps({
            "code": code,
            "name": base_name,
            "version": version,
            "vaf": vaf,
            "active": active,
            "genes": norm_genes,
        })
        db.execute(
            text(
                "INSERT INTO mdx.audit_logs (user_id, entity_type, entity_id, action, details) VALUES (NULL, 'panel', :eid, 'create_vpanel_api', CAST(:det AS jsonb))"
            ),
            {"eid": vp_id, "det": det},
        )
    except Exception:
        # Audit is best-effort; don't fail creation if audit insert fails
        pass

    # Persist transaction so created vpanel is visible outside this request
    db.commit()

    # Return the created vpanel
    row = db.execute(
        text(
            """
            SELECT v.id, v.code, COALESCE(v.name, v.code) AS name, v.vaf, v.active,
                   v.genes, v.allowed_panels,
                   v.updated_at
            FROM mdx.vpanels v
            WHERE v.id = :id
            """
        ),
        {"id": vp_id},
    ).mappings().first()
    return dict(row)


class VPanelActiveUpdate(BaseModel):
    active: bool


@router.patch("/{code}/active")
def set_active_by_code(
    code: str,
    body: VPanelActiveUpdate,
    db: Session = Depends(get_db),
    x_api_key: Optional[str] = Header(None),
):
    _require_api_key(x_api_key)
    res = db.execute(text("UPDATE mdx.vpanels SET active = :a WHERE code = :c"), {"a": body.active, "c": code})
    if res.rowcount == 0:
        raise HTTPException(status_code=404, detail="VPanel not found")
    db.commit()
    row = db.execute(
        text(
            "SELECT id, code, COALESCE(name, code) AS name, version, vaf, active, genes, updated_at FROM mdx.vpanels WHERE code = :c"
        ),
        {"c": code},
    ).mappings().first()
    return dict(row)


@router.patch("/by-name/{name}/active")
def set_active_by_name(
    name: str,
    body: VPanelActiveUpdate,
    db: Session = Depends(get_db),
    x_api_key: Optional[str] = Header(None),
):
    _require_api_key(x_api_key)
    # Guard against ambiguous names
    ids = db.execute(text("SELECT id FROM mdx.vpanels WHERE name = :n"), {"n": name}).scalars().all()
    if not ids:
        raise HTTPException(status_code=404, detail="VPanel name not found")
    if len(ids) > 1:
        raise HTTPException(status_code=409, detail="Multiple vpanels share this name; use code endpoint")
    vid = ids[0]
    db.execute(text("UPDATE mdx.vpanels SET active = :a WHERE id = :id"), {"a": body.active, "id": vid})
    db.commit()
    row = db.execute(
        text("SELECT id, code, COALESCE(name, code) AS name, version, vaf, active, genes, updated_at FROM mdx.vpanels WHERE id = :id"),
        {"id": vid},
    ).mappings().first()
    return dict(row)
