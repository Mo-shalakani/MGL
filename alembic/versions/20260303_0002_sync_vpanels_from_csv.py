"""Sync mdx.vpanels from 7.resources/vpanels.csv.

Revision ID: 20260303_0002
Revises: 20260303_0001
Create Date: 2026-03-03 13:00:00
"""
from __future__ import annotations

import csv
import json
import os
import re
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from alembic import op
from sqlalchemy import text


# revision identifiers, used by Alembic.
revision = "20260303_0002"
down_revision = "20260303_0001"
branch_labels = None
depends_on = None


_VERSION_SUFFIX_RE = re.compile(r"^\s*(?P<name>.+?)\s*[vV]\s*(?P<version>[0-9]+(?:\.[0-9]+)?)\s*$")


def _parse_version_key(version: str) -> tuple[int, int]:
    parts = (version or "").strip().split(".")
    try:
        major = int(parts[0])
    except Exception:
        major = 0
    try:
        minor = int(parts[1]) if len(parts) > 1 else 0
    except Exception:
        minor = 0
    return major, minor


def _normalize_genes(raw: str) -> list[str]:
    seen: set[str] = set()
    genes: list[str] = []
    for part in (raw or "").split(","):
        gene = (part or "").strip().upper()
        if not gene:
            continue
        if gene not in seen:
            seen.add(gene)
            genes.append(gene)
    return genes


def _parse_name_version(raw_name: str) -> tuple[str, str]:
    """Parse '<name>v<version>' only when version is a clean suffix.

    Any ambiguous or inconsistent format defaults to version 1.0.
    """
    candidate = (raw_name or "").strip()
    m = _VERSION_SUFFIX_RE.match(candidate)
    if not m:
        return candidate, "1.0"
    name = (m.group("name") or "").strip()
    version = (m.group("version") or "").strip()
    if not name or not version:
        return candidate, "1.0"
    return name, version


def _vaf_for_panel_base(panel_base: str) -> Decimal:
    if panel_base == "RMH200Solid":
        return Decimal("0.03")
    if panel_base == "Haemonc":
        return Decimal("0.01")
    # Defensive fallback for future discovered panel bases.
    return Decimal("0.05")


def _insert_audit(bind, *, entity_type: str, entity_id: int, action: str, details: dict) -> None:
    bind.execute(
        text(
            """
            INSERT INTO mdx.audit_logs (user_id, entity_type, entity_id, action, details)
            VALUES (NULL, :entity_type, :entity_id, :action, CAST(:details AS jsonb))
            """
        ),
        {
            "entity_type": entity_type,
            "entity_id": entity_id,
            "action": action,
            "details": json.dumps(details, default=str),
        },
    )


def _discover_master_targets(bind) -> list[dict]:
    rows = bind.execute(
        text(
            """
            SELECT id, name, version, panel_label, panel_base, genes, updated_at
            FROM mdx.vpanels
            WHERE active = TRUE
              AND panel_base IN ('RMH200Solid', 'Haemonc')
              AND name = panel_base
              AND lower(panel_label) = lower(name || 'v' || version)
            """
        )
    ).mappings().all()

    by_base: dict[str, dict] = {}
    for row in rows:
        base = str(row["panel_base"])
        existing = by_base.get(base)
        if existing is None:
            by_base[base] = dict(row)
            continue
        existing_ver = _parse_version_key(str(existing["version"]))
        current_ver = _parse_version_key(str(row["version"]))
        if current_ver > existing_ver:
            by_base[base] = dict(row)
            continue
        if current_ver == existing_ver and row["updated_at"] and existing.get("updated_at") and row["updated_at"] > existing["updated_at"]:
            by_base[base] = dict(row)

    masters: list[dict] = []
    for base in ("RMH200Solid", "Haemonc"):
        row = by_base.get(base)
        if not row:
            continue
        genes = tuple((str(g).strip().upper() for g in (row.get("genes") or []) if g))
        masters.append(
            {
                "panel_base": base,
                "panel_label": str(row["panel_label"]),
                "genes": genes,
            }
        )
    return masters


def upgrade() -> None:
    bind = op.get_bind()

    masters = _discover_master_targets(bind)
    if len(masters) < 2:
        raise RuntimeError(
            "Could not discover both active master rows for RMH200Solid and Haemonc. "
            "Fix master rows first, then rerun migration."
        )

    csv_path = Path(__file__).resolve().parents[2] / "7.resources" / "vpanels.csv"
    if not csv_path.exists():
        raise RuntimeError(f"Expected CSV not found: {csv_path}")

    report: dict[str, object] = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "csv_path": str(csv_path),
        "masters": [
            {
                "panel_base": m["panel_base"],
                "panel_label": m["panel_label"],
                "gene_count": len(m["genes"]),
            }
            for m in masters
        ],
        "inserted": [],
        "updated": [],
        "deactivated": [],
        "skipped": [],
        "sample_remaps": [],
    }

    desired: dict[tuple[str, str, str], dict] = {}
    with csv_path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.reader(fh)
        for i, row in enumerate(reader, start=1):
            if len(row) < 2:
                continue
            raw_name = (row[0] or "").strip()
            if not raw_name:
                continue
            genes = _normalize_genes(row[1])
            if not genes:
                continue

            name, version = _parse_name_version(raw_name)
            for master in masters:
                key = (name, version, master["panel_label"])
                master_gene_set = set(master["genes"])
                missing = sorted([g for g in genes if g not in master_gene_set])
                if missing:
                    skip_details = {
                        "csv_line": i,
                        "name": name,
                        "version": version,
                        "panel_label": master["panel_label"],
                        "reason": "genes_not_subset_of_master",
                        "missing_genes": missing,
                    }
                    cast_list = report["skipped"]
                    assert isinstance(cast_list, list)
                    cast_list.append(skip_details)
                    continue

                desired[key] = {
                    "name": name,
                    "version": version,
                    "panel_label": master["panel_label"],
                    "panel_base": master["panel_base"],
                    "vaf": _vaf_for_panel_base(master["panel_base"]),
                    "active": True,
                    "genes": genes,
                    "allowed_panels": [master["panel_label"]],
                }

    existing_rows = bind.execute(
        text(
            """
            SELECT id, name, version, panel_label, panel_base, vaf, active, genes, allowed_panels
            FROM mdx.vpanels
            """
        )
    ).mappings().all()
    existing_by_key = {(r["name"], r["version"], r["panel_label"]): dict(r) for r in existing_rows}

    for skipped in report["skipped"]:
        assert isinstance(skipped, dict)
        key = (skipped["name"], skipped["version"], skipped["panel_label"])
        existing = existing_by_key.get(key)
        _insert_audit(
            bind,
            entity_type="panel",
            entity_id=int(existing["id"]) if existing else 0,
            action="vpanel_skip",
            details=skipped,
        )

    desired_keys = set(desired.keys())

    inserted = report["inserted"]
    updated = report["updated"]
    assert isinstance(inserted, list)
    assert isinstance(updated, list)

    for key in sorted(desired_keys):
        row = desired[key]
        existing = existing_by_key.get(key)
        if existing is None:
            new_id = bind.execute(
                text(
                    """
                    INSERT INTO mdx.vpanels
                      (name, version, panel_label, panel_base, vaf, active, genes, allowed_panels)
                    VALUES
                      (:name, :version, :panel_label, :panel_base, :vaf, :active, :genes, :allowed_panels)
                    RETURNING id
                    """
                ),
                row,
            ).scalar_one()
            details = {
                "id": int(new_id),
                "name": row["name"],
                "version": row["version"],
                "panel_label": row["panel_label"],
                "panel_base": row["panel_base"],
                "gene_count": len(row["genes"]),
                "vaf": str(row["vaf"]),
            }
            inserted.append(details)
            _insert_audit(bind, entity_type="panel", entity_id=int(new_id), action="vpanel_insert", details=details)
            continue

        old_genes = [str(g).strip().upper() for g in (existing.get("genes") or []) if g]
        old_allowed = [str(g) for g in (existing.get("allowed_panels") or []) if g]
        old_vaf = Decimal(str(existing.get("vaf")))
        changed = {
            "active": bool(existing.get("active")) != True,
            "panel_base": str(existing.get("panel_base") or "") != row["panel_base"],
            "vaf": old_vaf != row["vaf"],
            "genes": old_genes != row["genes"],
            "allowed_panels": old_allowed != row["allowed_panels"],
        }
        if not any(changed.values()):
            continue

        bind.execute(
            text(
                """
                UPDATE mdx.vpanels
                SET panel_base = :panel_base,
                    vaf = :vaf,
                    active = TRUE,
                    genes = :genes,
                    allowed_panels = :allowed_panels
                WHERE id = :id
                """
            ),
            {
                "id": int(existing["id"]),
                "panel_base": row["panel_base"],
                "vaf": row["vaf"],
                "genes": row["genes"],
                "allowed_panels": row["allowed_panels"],
            },
        )

        details = {
            "id": int(existing["id"]),
            "name": row["name"],
            "version": row["version"],
            "panel_label": row["panel_label"],
            "changed": [k for k, v in changed.items() if v],
        }
        updated.append(details)
        _insert_audit(bind, entity_type="panel", entity_id=int(existing["id"]), action="vpanel_update", details=details)

    deactivated = report["deactivated"]
    assert isinstance(deactivated, list)
    deactivated_rows: list[dict] = []

    for key, existing in existing_by_key.items():
        if key in desired_keys:
            continue
        if not bool(existing.get("active")):
            continue

        bind.execute(
            text("UPDATE mdx.vpanels SET active = FALSE WHERE id = :id"),
            {"id": int(existing["id"])},
        )
        details = {
            "id": int(existing["id"]),
            "name": existing["name"],
            "version": existing["version"],
            "panel_label": existing["panel_label"],
            "reason": "missing_from_csv_or_skipped",
        }
        deactivated.append(details)
        deactivated_rows.append(dict(existing))
        _insert_audit(bind, entity_type="panel", entity_id=int(existing["id"]), action="vpanel_deactivate", details=details)

    # Safety-first rule:
    # Keep historical sample links untouched, even when a vpanel is deactivated.
    # This preserves provenance and avoids accidental "silent upgrades" across versions.
    sample_remaps = report["sample_remaps"]
    assert isinstance(sample_remaps, list)

    summary = {
        "inserted": len(report["inserted"]),
        "updated": len(report["updated"]),
        "deactivated": len(report["deactivated"]),
        "skipped": len(report["skipped"]),
        "sample_remaps": len(report["sample_remaps"]),
    }
    report["summary"] = summary

    repo_root = Path(__file__).resolve().parents[2]
    report_dir_env = os.getenv("VPANEL_MIGRATION_REPORT_DIR", "")
    if report_dir_env:
        report_dir = Path(report_dir_env)
        if not report_dir.is_absolute():
            report_dir = repo_root / report_dir
    else:
        report_dir = repo_root / "001.reports"
    report_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    report_path = report_dir / f"vpanels_migration_{stamp}.json"
    report_path.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")


def downgrade() -> None:
    """Data migrations are intentionally forward-only.

    Reversing this safely requires a pre-migration DB backup or custom replay from
    audit details.
    """
