from __future__ import annotations

import re
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..vpanel_labels import (
    base_from_allowed_panel_label,
    canonical_allowed_panel_label_versioned,
    parse_allowed_panel_label,
)


router = APIRouter(prefix="/api/vpanels", tags=["vpanels"])


_GENERIC_VERSIONED_LABEL_RE = re.compile(r"^\s*(.+?)\s*v\s*([0-9]+(?:\.[0-9]+)?)\s*$", re.IGNORECASE)


def _parse_generic_versioned_label(raw: str | None) -> tuple[str, str, str] | None:
    """Parse generic versioned labels like 'MyPanelv2.0' for master bootstrap."""
    if not raw:
        return None
    m = _GENERIC_VERSIONED_LABEL_RE.match(raw.strip())
    if not m:
        return None
    base = (m.group(1) or "").strip()
    version = (m.group(2) or "").strip()
    if not base or not version:
        return None
    return base, version, f"{base}v{version}"


def _require_api_key(x_api_key: Optional[str]) -> None:
    settings = get_settings()
    expected = getattr(settings, "api_key", None) or "dev-api-key"
    if x_api_key != expected:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid API key")


class VirtualPanelCreate(BaseModel):
    code: Optional[str] = None
    name: Optional[str] = None
    vaf: float = Field(ge=0.0, le=1.0)
    active: Optional[bool] = True
    genes: list[str]
    allowed_panels: Optional[list[str]] = None
    master: Optional[bool] = False


class VirtualPanelActiveUpdate(BaseModel):
    active: bool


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
            SELECT v.id, v.name, v.version, v.panel_label, v.panel_base, v.vaf, v.active,
                   v.genes, v.allowed_panels, v.updated_at
            FROM mdx.vpanels v
            {wsql}
            ORDER BY v.active DESC, v.name, v.version, v.panel_base
            LIMIT 500
            """
        ),
        params,
    ).mappings().all()
    return [dict(r) for r in rows]


@router.get("/by-name-version")
def get_vpanel_by_name_version(
    name: str,
    version: str,
    panel_label: Optional[str] = None,
    db: Session = Depends(get_db),
    x_api_key: Optional[str] = Header(None),
):
    _require_api_key(x_api_key)
    if panel_label:
        row = db.execute(
            text(
                """
                SELECT v.id, v.name, v.version, v.panel_label, v.panel_base, v.vaf, v.active,
                       v.genes, v.allowed_panels, v.updated_at
                FROM mdx.vpanels v
                WHERE v.name = :name AND v.version = :version AND v.panel_label = :panel_label
                LIMIT 1
                """
            ),
            {"name": name, "version": version, "panel_label": panel_label},
        ).mappings().first()
    else:
        rows = db.execute(
            text(
                """
                SELECT v.id, v.name, v.version, v.panel_label, v.panel_base, v.vaf, v.active,
                       v.genes, v.allowed_panels, v.updated_at
                FROM mdx.vpanels v
                WHERE v.name = :name AND v.version = :version
                ORDER BY v.updated_at DESC
                LIMIT 2
                """
            ),
            {"name": name, "version": version},
        ).mappings().all()
        if len(rows) > 1:
            raise HTTPException(
                status_code=409,
                detail="Multiple virtual panels share this name/version; specify panel_label",
            )
        row = rows[0] if rows else None

    if not row:
        raise HTTPException(status_code=404, detail="Virtual Panel not found")
    return dict(row)


@router.post("")
def create_vpanel(
    body: VirtualPanelCreate,
    db: Session = Depends(get_db),
    x_api_key: Optional[str] = Header(None),
):
    _require_api_key(x_api_key)

    raw_name = (body.name or "").strip() or None
    vaf = float(body.vaf)
    active = bool(body.active) if body.active is not None else True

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

    is_master = bool(body.master)
    aps: list[str] = []
    for ap in body.allowed_panels or []:
        if is_master:
            parsed_generic = _parse_generic_versioned_label(ap)
            if not parsed_generic:
                raise HTTPException(
                    status_code=422,
                    detail=f"invalid allowed_panels entry (version required): {ap}",
                )
            canon = parsed_generic[2]
        else:
            canon = canonical_allowed_panel_label_versioned(ap)
            if not canon:
                raise HTTPException(
                    status_code=422,
                    detail=f"invalid allowed_panels entry (version required): {ap}",
                )
        if canon not in aps:
            aps.append(canon)
    if not aps:
        raise HTTPException(status_code=422, detail="at least one allowed_panels entry is required")

    base_name = raw_name or ""
    version = None
    m = re.search(r"(?i)\s*v\s*([0-9]+(?:\.[0-9]+)?)\s*$", base_name or "")
    if m:
        version = m.group(1)
        base_name = re.sub(r"(?i)\s*v\s*[0-9]+(?:\.[0-9]+)?\s*$", "", base_name).strip()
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

    warnings: list[str] = []
    created: list[dict[str, object]] = []
    for label in aps:
        parsed_std = parse_allowed_panel_label(label)
        parsed_generic = _parse_generic_versioned_label(label)
        if is_master:
            if not parsed_generic:
                raise HTTPException(status_code=422, detail=f"invalid panel label: {label}")
            parsed_base = parsed_generic[0]
            parsed_version = parsed_generic[1]
        else:
            if not parsed_std or not parsed_std.version:
                raise HTTPException(status_code=422, detail=f"invalid panel label: {label}")
            parsed_base = parsed_std.base
            parsed_version = parsed_std.version

        # Master bootstrap mode:
        # - allow creating a panel even when no pre-existing master exists.
        # - enforce that provided name/version align with associated panel label.
        if is_master:
            if parsed_base != base_name or parsed_version != version:
                raise HTTPException(
                    status_code=422,
                    detail=(
                        f"master=true requires name/version to match allowed_panels label; "
                        f"got name='{base_name}' version='{version}' label='{label}'"
                    ),
                )
        else:
            master = db.execute(
                text(
                    """
                SELECT genes
                FROM mdx.vpanels
                WHERE name = :n
                  AND version = :v
                  AND panel_label = :panel_label
                LIMIT 1
                """
            ),
                {"n": parsed_base, "v": parsed_version, "panel_label": label},
            ).mappings().first()
            if not master:
                warnings.append(f"{label}: no master panel found")
                continue

            canon = {str(g).strip().upper() for g in (master.get("genes") or []) if g}
            missing = [g for g in norm_genes if g not in canon]
            if missing:
                warnings.append(f"{label}: missing {', '.join(missing[:10])}{'...' if len(missing)>10 else ''}")
                continue

        panel_base = base_from_allowed_panel_label(label) or parsed_base
        vp_id = db.execute(
            text(
                """
                INSERT INTO mdx.vpanels (name, version, panel_label, panel_base, vaf, active, genes, allowed_panels)
                VALUES (:name, :version, :panel_label, :panel_base, :vaf, :active, :genes, :allowed_panels)
                RETURNING id
                """
            ),
            {
                "name": base_name,
                "version": version,
                "panel_label": label,
                "panel_base": panel_base,
                "vaf": vaf,
                "active": active,
                "genes": norm_genes,
                "allowed_panels": [label],
            },
        ).scalar_one()
        created.append({"id": vp_id, "panel_label": label, "panel_base": panel_base})

    if not created:
        raise HTTPException(status_code=422, detail="; ".join(warnings) if warnings else "no virtual panels created")

    try:
        import json as _json

        det = _json.dumps(
            {
                "name": base_name,
                "version": version,
                "vaf": vaf,
                "active": active,
                "genes": norm_genes,
                "created": created,
                "warnings": warnings,
                "master": is_master,
            }
        )
        for item in created:
            db.execute(
                text(
                    "INSERT INTO mdx.audit_logs (user_id, entity_type, entity_id, action, details) "
                    "VALUES (NULL, 'panel', :eid, 'create_vpanel_api', CAST(:det AS jsonb))"
                ),
                {"eid": int(item["id"]), "det": det},
            )
    except Exception:
        pass

    db.commit()

    rows = db.execute(
        text(
            """
            SELECT v.id, v.name, v.version, v.panel_label, v.panel_base, v.vaf, v.active,
                   v.genes, v.allowed_panels, v.updated_at
            FROM mdx.vpanels v
            WHERE v.id = ANY(CAST(:ids AS bigint[]))
            ORDER BY v.name, v.version, v.panel_base
            """
        ),
        {"ids": [int(item["id"]) for item in created]},
    ).mappings().all()
    resp = {"created": [dict(r) for r in rows]}
    if warnings:
        resp["warnings"] = warnings
    return resp


@router.patch("/by-name-version/active")
def set_active_by_name_version(
    name: str,
    version: str,
    panel_label: str,
    body: VirtualPanelActiveUpdate,
    db: Session = Depends(get_db),
    x_api_key: Optional[str] = Header(None),
):
    _require_api_key(x_api_key)
    res = db.execute(
        text("UPDATE mdx.vpanels SET active=:a WHERE name=:n AND version=:v AND panel_label=:p"),
        {"a": body.active, "n": name, "v": version, "p": panel_label},
    )
    if res.rowcount == 0:
        raise HTTPException(status_code=404, detail="Virtual Panel not found")
    db.commit()
    row = db.execute(
        text(
            """
            SELECT id, name, version, panel_label, panel_base, vaf, active, genes, allowed_panels, updated_at
            FROM mdx.vpanels
            WHERE name=:n AND version=:v AND panel_label=:p
            """
        ),
        {"n": name, "v": version, "p": panel_label},
    ).mappings().first()
    return dict(row)
