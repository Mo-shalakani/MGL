from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException, status
from pydantic import BaseModel, Field
from typing import Optional
from sqlalchemy import text
from sqlalchemy.orm import Session
from pathlib import Path

from ..db import get_db
from ..config import get_settings


router = APIRouter(prefix="/api/panels", tags=["panels"])


def _require_api_key(x_api_key: Optional[str]) -> None:
    expected = get_settings().api_key
    if x_api_key != expected:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid API key")


class PanelCreate(BaseModel):
    ngs_panel: str = Field(..., description="Short code for the panel, e.g., SOLID_50")
    version: Optional[str] = Field(None, description="Version string like '1.0'; auto-increment if omitted")
    ngs_panel_full_name: Optional[str] = Field(None, description="Human-friendly full name")
    ngs_bed_file: str = Field(..., description="Path to BED file; absolute or relative to RESOURCES_LOCATION")


@router.get("")
def list_panels(db: Session = Depends(get_db), x_api_key: Optional[str] = Header(None)):
    _require_api_key(x_api_key)
    rows = db.execute(
        text(
            """
            SELECT id, ngs_panel, COALESCE(name, ngs_panel) AS name, COALESCE(ngs_panel_full_name, ngs_panel) AS ngs_panel_full_name,
                   COALESCE(version, '1.0') AS version, ngs_bed_file
            FROM mdx.panels
            ORDER BY ngs_panel, version
            """
        )
    ).mappings().all()
    return [dict(r) for r in rows]


@router.post("")
def create_panel(body: PanelCreate, db: Session = Depends(get_db), x_api_key: Optional[str] = Header(None)):
    _require_api_key(x_api_key)
    s = get_settings()

    code = (body.ngs_panel or "").strip()
    if not code:
        raise HTTPException(status_code=422, detail="ngs_panel is required")
    full_name = (body.ngs_panel_full_name or "").strip() or None

    # Resolve BED path
    bed = (body.ngs_bed_file or "").strip()
    if not bed:
        raise HTTPException(status_code=422, detail="ngs_bed_file is required")
    bed_path = Path(bed)
    if not bed_path.is_absolute():
        bed_path = Path(s.resources_root) / bed
    if not bed_path.exists():
        raise HTTPException(status_code=400, detail=f"BED file not found: {bed_path}")

    # Determine version
    version = (body.version or "").strip()
    if not version:
        # Auto-increment major version for this ngs_panel
        vers = [r[0] for r in db.execute(text("SELECT COALESCE(version,'1.0') FROM mdx.panels WHERE ngs_panel=:p"), {"p": code}).all()]
        def _to_major(v: str) -> int:
            try:
                return int(float(v))
            except Exception:
                return 0
        version = f"{(max([_to_major(v[0] if isinstance(v, (list, tuple)) else v) for v in vers]) + 1) if vers else 1}.0"

    # Enforce uniqueness on (ngs_panel, version)
    exists = db.execute(text("SELECT 1 FROM mdx.panels WHERE ngs_panel=:p AND COALESCE(version,'1.0')=:v"), {"p": code, "v": version}).scalar()
    if exists:
        raise HTTPException(status_code=409, detail="Panel with this (ngs_panel, version) already exists")

    pid = db.execute(
        text(
            """
            INSERT INTO mdx.panels (ngs_panel, name, ngs_panel_full_name, ngs_bed_file, version)
            VALUES (:p, :n, :fn, :bed, :ver)
            RETURNING id
            """
        ),
        {"p": code, "n": code, "fn": full_name, "bed": str(bed_path), "ver": version},
    ).scalar_one()
    db.commit()
    row = db.execute(text("SELECT id, ngs_panel, COALESCE(name, ngs_panel) AS name, ngs_panel_full_name, version, ngs_bed_file FROM mdx.panels WHERE id=:id"), {"id": pid}).mappings().first()
    return dict(row)

