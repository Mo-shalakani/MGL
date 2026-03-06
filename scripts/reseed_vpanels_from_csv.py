#!/usr/bin/env python3
from __future__ import annotations

"""
Reseed mdx.vpanels from a CSV file without dropping the table.

Teaching note:
- We upsert by stable business key: (name, version, panel_label).
- This preserves existing IDs when rows already exist, so sample.vpanel_id links
  remain valid for updated rows.
- Optional deactivation is scoped and reversible; hard deletes are avoided.
"""

import argparse
import csv
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from sqlalchemy import text

import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.db import SessionLocal  # noqa: E402
from app.vpanel_labels import base_from_allowed_panel_label  # noqa: E402


_GENERIC_VERSION_RE = re.compile(r"^\s*(.+?)\s*[Vv]\s*([0-9]+(?:\.[0-9]+)?)\s*$")
_GENE_RE = re.compile(r"^[A-Z0-9_.-]+$")


@dataclass(frozen=True)
class ParsedCsvRow:
    source_label: str
    name: str
    version: str
    genes: list[str]


def _parse_name_version(raw: str, default_version: str) -> tuple[str, str]:
    txt = (raw or "").strip()
    if not txt:
        raise ValueError("empty vpanel name")
    m = _GENERIC_VERSION_RE.match(txt)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    return txt, default_version


def _normalize_genes(raw_genes: str) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for g in (raw_genes or "").split(","):
        gg = g.strip().upper()
        if not gg:
            continue
        if not _GENE_RE.fullmatch(gg):
            raise ValueError(f"invalid gene symbol: {g!r}")
        if gg not in seen:
            seen.add(gg)
            out.append(gg)
    if not out:
        raise ValueError("row has no valid genes")
    return out


def _read_csv(csv_path: Path, default_version: str) -> list[ParsedCsvRow]:
    rows: list[ParsedCsvRow] = []
    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.reader(fh)
        for idx, row in enumerate(reader, start=1):
            if not row:
                continue
            if len(row) < 2:
                raise ValueError(f"line {idx}: expected 2 columns (label, genes)")
            raw_label = row[0].strip()
            raw_genes = row[1].strip()
            if not raw_label:
                continue
            name, version = _parse_name_version(raw_label, default_version=default_version)
            genes = _normalize_genes(raw_genes)
            rows.append(
                ParsedCsvRow(
                    source_label=raw_label,
                    name=name,
                    version=version,
                    genes=genes,
                )
            )
    if not rows:
        raise ValueError(f"no data rows found in {csv_path}")
    return rows


def _rows_from_json_payload(payload: object, default_version: str) -> list[ParsedCsvRow]:
    rows_in: list[dict] = []
    if isinstance(payload, dict):
        if isinstance(payload.get("rows"), list):
            rows_in = [r for r in payload["rows"] if isinstance(r, dict)]
        elif isinstance(payload.get("vpanels"), list):
            rows_in = [r for r in payload["vpanels"] if isinstance(r, dict)]
    elif isinstance(payload, list):
        rows_in = [r for r in payload if isinstance(r, dict)]

    rows: list[ParsedCsvRow] = []
    for i, r in enumerate(rows_in, start=1):
        raw_label = str(r.get("source_label") or r.get("name") or "").strip()
        if not raw_label:
            raise ValueError(f"json row {i}: missing source_label/name")
        name, version = _parse_name_version(raw_label, default_version=default_version)
        genes_val = r.get("genes")
        if isinstance(genes_val, list):
            raw_genes = ",".join(str(g) for g in genes_val)
        else:
            raw_genes = str(genes_val or "")
        genes = _normalize_genes(raw_genes)
        rows.append(ParsedCsvRow(source_label=raw_label, name=name, version=version, genes=genes))
    if not rows:
        raise ValueError("json payload contains no usable rows")
    return rows


def _load_input_rows(input_path: Path, default_version: str) -> tuple[list[ParsedCsvRow], dict]:
    """Load rows from plain CSV or JSON export/report format.

    Supported JSON shapes:
    - Report object with "csv": "<path>" (replays source CSV)
    - Object/list with explicit rows in "rows"/"vpanels"
    """
    text_head = input_path.read_text(encoding="utf-8-sig")[:256].lstrip()
    metadata: dict = {}
    if text_head.startswith("{") or text_head.startswith("["):
        payload = json.loads(input_path.read_text(encoding="utf-8-sig"))
        if isinstance(payload, dict):
            metadata = {
                "allowed_panels": payload.get("allowed_panels"),
                "vaf_map": payload.get("vaf_map"),
            }
            src_csv = payload.get("csv")
            if isinstance(src_csv, str) and src_csv.strip():
                src_path = Path(src_csv.strip())
                if not src_path.is_absolute():
                    src_path = (ROOT / src_path).resolve()
                if src_path.exists():
                    rows = _read_csv(src_path, default_version=default_version)
                    metadata["source_csv"] = str(src_path)
                    return rows, metadata
        rows = _rows_from_json_payload(payload, default_version=default_version)
        return rows, metadata

    return _read_csv(input_path, default_version=default_version), metadata


def _parse_allowed_panels(raw: str) -> list[str]:
    panels = [p.strip() for p in raw.split(",") if p.strip()]
    if not panels:
        raise ValueError("allowed-panels cannot be empty")
    return panels


def _parse_vaf_map(raw: str, allowed_panels: Iterable[str], default_vaf: float) -> dict[str, float]:
    out = {p: float(default_vaf) for p in allowed_panels}
    if not raw.strip():
        return out
    for chunk in raw.split(","):
        part = chunk.strip()
        if not part:
            continue
        if "=" not in part:
            raise ValueError(f"invalid vaf-map entry: {part!r} (expected panel=value)")
        panel, vaf_txt = part.split("=", 1)
        panel = panel.strip()
        if panel not in out:
            raise ValueError(f"vaf-map panel not in allowed-panels: {panel}")
        vaf = float(vaf_txt.strip())
        if not (0.0 <= vaf <= 1.0):
            raise ValueError(f"vaf out of range [0,1] for {panel}: {vaf}")
        out[panel] = vaf
    return out


def _normalize_vaf_map_dict(raw: dict, allowed_panels: Iterable[str], default_vaf: float) -> dict[str, float]:
    out = {p: float(default_vaf) for p in allowed_panels}
    for k, v in (raw or {}).items():
        panel = str(k).strip()
        if panel not in out:
            continue
        val = float(v)
        if not (0.0 <= val <= 1.0):
            raise ValueError(f"vaf out of range [0,1] for {panel}: {val}")
        out[panel] = val
    return out


def _panel_base_for_label(label: str) -> str:
    base = base_from_allowed_panel_label(label)
    if base:
        return base
    m = _GENERIC_VERSION_RE.match(label)
    return m.group(1).strip() if m else label.strip()


def _key(name: str, version: str, panel_label: str) -> tuple[str, str, str]:
    return (name, version, panel_label)


def main() -> int:
    p = argparse.ArgumentParser(description="Reseed mdx.vpanels from CSV (safe upsert, optional deactivate).")
    p.add_argument("--csv", default="7.resources/vpanels.csv", help="Path to source CSV file")
    p.add_argument("--allowed-panels", default="", help="Comma-separated panel labels")
    p.add_argument("--default-version", default="1.0", help="Fallback version if label has no version suffix")
    p.add_argument("--default-vaf", type=float, default=0.03, help="Default VAF for panel labels not in --vaf-map")
    p.add_argument(
        "--vaf-map",
        default="",
        help="Comma-separated panel=vaf overrides",
    )
    p.add_argument(
        "--deactivate-missing",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Deactivate rows not present in CSV (scoped by --deactivate-scope)",
    )
    p.add_argument(
        "--deactivate-scope",
        choices=["panel-labels", "all"],
        default="panel-labels",
        help="Scope for deactivating rows missing from CSV",
    )
    p.add_argument("--dry-run", action="store_true", help="Execute writes then rollback and print report")
    p.add_argument(
        "--report-out",
        default="",
        help="Optional JSON report path (default: prints only).",
    )
    args = p.parse_args()

    if not (0.0 <= args.default_vaf <= 1.0):
        raise SystemExit("--default-vaf must be between 0 and 1")

    csv_path = Path(args.csv)
    if not csv_path.exists():
        raise SystemExit(f"CSV file not found: {csv_path}")

    parsed_rows, input_meta = _load_input_rows(csv_path, default_version=args.default_version)

    allowed_src = args.allowed_panels.strip()
    if not allowed_src and isinstance(input_meta.get("allowed_panels"), list):
        allowed_src = ",".join(str(x).strip() for x in input_meta["allowed_panels"] if str(x).strip())
    if not allowed_src:
        allowed_src = "RMH200Solidv3.0,Haemoncv3.1"
    allowed_panels = _parse_allowed_panels(allowed_src)

    if args.vaf_map.strip():
        vaf_map = _parse_vaf_map(args.vaf_map, allowed_panels, args.default_vaf)
    elif isinstance(input_meta.get("vaf_map"), dict):
        vaf_map = _normalize_vaf_map_dict(input_meta["vaf_map"], allowed_panels, args.default_vaf)
    else:
        vaf_map = {p: float(args.default_vaf) for p in allowed_panels}

    report: dict = {
        "csv": str(csv_path),
        "input_format": "json" if csv_path.suffix.lower() == ".json" or csv_path.read_text(encoding="utf-8-sig")[:1] in ("{", "[") else "csv",
        "dry_run": bool(args.dry_run),
        "allowed_panels": allowed_panels,
        "vaf_map": vaf_map,
        "rows_in_csv": len(parsed_rows),
        "created": 0,
        "updated": 0,
        "unchanged": 0,
        "deactivated": 0,
        "errors": [],
        "notes": [],
        "at_utc": datetime.now(timezone.utc).isoformat(),
    }
    if input_meta.get("source_csv"):
        report["source_csv"] = input_meta["source_csv"]

    target_keys: set[tuple[str, str, str]] = set()

    with SessionLocal() as db:
        try:
            for r in parsed_rows:
                for panel_label in allowed_panels:
                    panel_base = _panel_base_for_label(panel_label)
                    row_vaf = float(vaf_map[panel_label])
                    target_keys.add(_key(r.name, r.version, panel_label))

                    existing = db.execute(
                        text(
                            """
                            SELECT id, panel_base, vaf, active, genes, allowed_panels
                            FROM mdx.vpanels
                            WHERE name = :name AND version = :version AND panel_label = :panel_label
                            LIMIT 1
                            """
                        ),
                        {"name": r.name, "version": r.version, "panel_label": panel_label},
                    ).mappings().first()

                    payload = {
                        "name": r.name,
                        "version": r.version,
                        "panel_label": panel_label,
                        "panel_base": panel_base,
                        "vaf": row_vaf,
                        "active": True,
                        "genes": r.genes,
                        "allowed_panels": [panel_label],
                    }

                    if existing:
                        changed = (
                            (existing.get("panel_base") or "") != payload["panel_base"]
                            or float(existing.get("vaf") or 0) != float(payload["vaf"])
                            or bool(existing.get("active")) is not True
                            or list(existing.get("genes") or []) != payload["genes"]
                            or list(existing.get("allowed_panels") or []) != payload["allowed_panels"]
                        )
                        if changed:
                            db.execute(
                                text(
                                    """
                                    UPDATE mdx.vpanels
                                    SET panel_base=:panel_base,
                                        vaf=:vaf,
                                        active=:active,
                                        genes=:genes,
                                        allowed_panels=:allowed_panels
                                    WHERE id=:id
                                    """
                                ),
                                {
                                    "id": existing["id"],
                                    "panel_base": payload["panel_base"],
                                    "vaf": payload["vaf"],
                                    "active": payload["active"],
                                    "genes": payload["genes"],
                                    "allowed_panels": payload["allowed_panels"],
                                },
                            )
                            report["updated"] += 1
                        else:
                            report["unchanged"] += 1
                    else:
                        db.execute(
                            text(
                                """
                                INSERT INTO mdx.vpanels
                                    (name, version, panel_label, panel_base, vaf, active, genes, allowed_panels)
                                VALUES
                                    (:name, :version, :panel_label, :panel_base, :vaf, :active, :genes, :allowed_panels)
                                """
                            ),
                            payload,
                        )
                        report["created"] += 1

            if args.deactivate_missing:
                if args.deactivate_scope == "panel-labels":
                    rows = db.execute(
                        text(
                            """
                            SELECT id, name, version, panel_label
                            FROM mdx.vpanels
                            WHERE panel_label = ANY(CAST(:labels AS text[]))
                            """
                        ),
                        {"labels": allowed_panels},
                    ).mappings().all()
                else:
                    rows = db.execute(
                        text("SELECT id, name, version, panel_label FROM mdx.vpanels")
                    ).mappings().all()

                deactivate_ids: list[int] = []
                for rr in rows:
                    k = _key(str(rr["name"]), str(rr["version"]), str(rr["panel_label"]))
                    if k not in target_keys and bool(rr.get("active")):
                        deactivate_ids.append(int(rr["id"]))

                if deactivate_ids:
                    db.execute(
                        text("UPDATE mdx.vpanels SET active = FALSE WHERE id = ANY(CAST(:ids AS bigint[]))"),
                        {"ids": deactivate_ids},
                    )
                    report["deactivated"] = len(deactivate_ids)

            # Validation guard: ensure at least one active row remains in scope.
            if args.deactivate_scope == "panel-labels":
                active_after = int(
                    db.execute(
                        text(
                            "SELECT COUNT(*) FROM mdx.vpanels WHERE active = TRUE AND panel_label = ANY(CAST(:labels AS text[]))"
                        ),
                        {"labels": allowed_panels},
                    ).scalar_one()
                )
            else:
                active_after = int(
                    db.execute(text("SELECT COUNT(*) FROM mdx.vpanels WHERE active = TRUE")).scalar_one()
                )

            if active_after == 0:
                raise RuntimeError("validation failed: reseed would leave zero active vpanels in selected scope")

            # Additional informational validation for sample links.
            linked_samples = int(
                db.execute(text("SELECT COUNT(*) FROM mdx.samples WHERE vpanel_id IS NOT NULL")).scalar_one()
            )
            report["notes"].append(f"samples_with_vpanel_id_after={linked_samples}")

            if args.dry_run:
                db.rollback()
                report["notes"].append("transaction rolled back (dry-run)")
            else:
                db.commit()

        except Exception as e:
            db.rollback()
            report["errors"].append(str(e))
            txt = json.dumps(report, indent=2, sort_keys=True)
            if args.report_out:
                out = Path(args.report_out)
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text(txt, encoding="utf-8")
            print(txt)
            raise SystemExit(1)

    txt = json.dumps(report, indent=2, sort_keys=True)
    if args.report_out:
        out = Path(args.report_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(txt, encoding="utf-8")
    print(txt)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
