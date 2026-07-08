from __future__ import annotations
from collections.abc import Iterable, Mapping
from datetime import date, datetime
from decimal import Decimal
import json
import os
import re
from pathlib import Path
from typing import Any

import pandas as pd
from sqlalchemy import text


"""
Build TrendA input CSVs from the MarsGenLab database.

Teaching note:
- TrendA's web pages already expect a tidy CSV with one row per sequencing run.
- MGL already imports the authoritative pool/run/sample/InterOp information into
  Postgres, so the safest integration is to export that DB state into the same
  CSV shape instead of re-discovering run folders from the filesystem.
"""




TRENDA_COLUMNS = [
    "Machine",
    "Run Name",
    "Date",
    "Pool ID",
    "Pipeline",
    "Side",
    "Reagent Kit",
    "Samplesheet Match",
    "Samplesheet",
    "Cluster Count",
    "Cluster Count Pf",
    "Error Rate",
    "First Cycle Intensity",
    "% >= Q30",
    "% Occupied",
    "Projected Yield G",
    "Yield G",
    "Reads",
    "% Read Pf",
    "% Aligned",
]


MGL_TRENDA_SQL = """
WITH pool_runs AS (
    SELECT
        p.id AS pool_pk,
        p.pool_code,
        p.pipeline,
        p.created_at AS pool_created_at,
        r.id AS run_pk,
        r.run_name,
        r.set_up_date,
        p.run_folder_id,
        irs.run_folder AS interop_run_folder,
        irs.cluster_count,
        irs.cluster_count_pf,
        irs.error_rate,
        irs.first_cycle_intensity,
        irs.percent_aligned,
        irs.percent_gt_q30,
        irs.percent_occupied,
        irs.projected_yield_g,
        irs.reads,
        irs.reads_pf,
        irs.yield_g,
        irs.extras,
        irs.created_at AS interop_created_at,
        ROW_NUMBER() OVER (
            PARTITION BY p.id, COALESCE(irs.run_folder, r.run_name, p.run_folder_id)
            ORDER BY irs.created_at DESC NULLS LAST, r.set_up_date DESC NULLS LAST
        ) AS row_rank
    FROM mdx.pools p
    LEFT JOIN mdx.runs r
      ON r.pool_id = p.id
      OR (p.run_folder_id IS NOT NULL AND r.run_name = p.run_folder_id)
    LEFT JOIN mdx.interop_run_summary irs
      ON irs.run_id = r.id
      OR irs.run_folder = r.run_name
      OR (p.run_folder_id IS NOT NULL AND irs.run_folder = p.run_folder_id)
    WHERE irs.id IS NOT NULL
)
SELECT
    pr.*,
    sample_rollup.sample_count,
    sample_rollup.target_beds,
    sample_rollup.vpanels
FROM pool_runs pr
LEFT JOIN LATERAL (
    SELECT
        COUNT(s.id) AS sample_count,
        string_agg(DISTINCT NULLIF(btrim(s.target_bed), ''), ', ')
            FILTER (WHERE NULLIF(btrim(s.target_bed), '') IS NOT NULL) AS target_beds,
        string_agg(DISTINCT NULLIF(btrim(s.vpanel), ''), ', ')
            FILTER (WHERE NULLIF(btrim(s.vpanel), '') IS NOT NULL) AS vpanels
    FROM mdx.samples s
    WHERE s.pool_id = pr.pool_pk
      AND (pr.run_pk IS NULL OR s.run_id = pr.run_pk)
) sample_rollup ON TRUE
WHERE pr.row_rank = 1
ORDER BY COALESCE(pr.set_up_date, pr.interop_created_at, pr.pool_created_at), pr.pool_code;
"""


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _as_number(value: Any) -> float | int | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        value = float(value)
    if isinstance(value, (int, float)):
        return value
    text_value = _as_text(value)
    if not text_value:
        return None
    try:
        return float(text_value)
    except ValueError:
        return None


def _as_pf_percent(reads_pf: Any, reads: Any) -> float | None:
    """Return Reads Pf as a percent for TrendA display.

    InterOp imports provide ``Reads Pf`` as a raw read count. The TrendA graph
    should show the pass-filter rate, so derive that rate at the UI/export
    mapping boundary without mutating the original imported value.
    """
    reads_pf_num = _as_number(reads_pf)
    reads_num = _as_number(reads)
    if reads_pf_num is None or reads_num is None or reads_num <= 0:
        return None
    return (float(reads_pf_num) / float(reads_num)) * 100.0


def _as_extras(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, dict) else {}
        except json.JSONDecodeError:
            return {}
    return {}


def _machine_from_run_name(run_name: str) -> str:
    if "LH00575" in run_name:
        return "LH00575"
    if "A00420" in run_name:
        return "A00420"
    parts = run_name.split("_")
    return parts[1] if len(parts) >= 2 and parts[1] else "Unknown"


def _date_from_run_name(run_name: str) -> str | None:
    match = re.match(r"^(\d{8})_", run_name or "")
    if not match:
        return None
    try:
        return datetime.strptime(match.group(1), "%Y%m%d").date().isoformat()
    except ValueError:
        return None


def _date_from_value(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text_value = _as_text(value)
    if len(text_value) >= 10:
        return text_value[:10]
    return None


def _run_date(record: Mapping[str, Any], run_name: str) -> str:
    return (
        _date_from_run_name(run_name)
        or _date_from_value(record.get("set_up_date"))
        or _date_from_value(record.get("interop_created_at"))
        or _date_from_value(record.get("pool_created_at"))
        or ""
    )


def _side_from_run_name(run_name: str) -> str:
    parts = (run_name or "").split("_")
    if len(parts) >= 4 and parts[3]:
        first = parts[3][0].upper()
        if first in {"A", "B"}:
            return first
    return "No data"


def _first_extra(extras: Mapping[str, Any], keys: tuple[str, ...]) -> str:
    for key in keys:
        value = _as_text(extras.get(key))
        if value:
            return value
    return ""


def _samplesheet_match_label(record: Mapping[str, Any]) -> str:
    target_beds = _as_text(record.get("target_beds"))
    vpanels = _as_text(record.get("vpanels"))
    haystack = f"{target_beds} {vpanels}".lower()
    matches: list[str] = []
    if "rmh" in haystack:
        matches.append("RMH")
    if "haem" in haystack:
        matches.append("HAEM")
    if matches:
        return ",".join(matches) + " (MGL DB)"
    if target_beds:
        return f"{target_beds} (MGL DB)"
    pipeline = _as_text(record.get("pipeline"))
    return f"{pipeline} (MGL DB)" if pipeline else "MGL DB"


def _run_name(record: Mapping[str, Any]) -> str:
    return (
        _as_text(record.get("interop_run_folder"))
        or _as_text(record.get("run_name"))
        or _as_text(record.get("run_folder_id"))
    )


def _machine_filter_from_env() -> str | None:
    raw = os.getenv("TRENDA_MACHINE", "LH00575").strip()
    if not raw or raw.lower() in {"*", "all", "any"}:
        return None
    return raw


def build_trenda_dataframe(
    records: Iterable[Mapping[str, Any]],
    *,
    machine_filter: str | None = None,
) -> pd.DataFrame:
    """Convert MGL DB rows into the CSV shape consumed by ``website.py``."""
    rows: list[dict[str, Any]] = []
    for record in records:
        run_name = _run_name(record)
        if not run_name:
            continue

        extras = _as_extras(record.get("extras"))
        side = _first_extra(extras, ("side", "Side")) or _side_from_run_name(run_name)
        reagent_kit = _first_extra(
            extras,
            ("reagent_kit", "reagent_kit_name", "Reagent Kit", "reagent"),
        ) or "No data"

        rows.append(
            {
                "Machine": _machine_from_run_name(run_name),
                "Run Name": run_name,
                "Date": _run_date(record, run_name),
                "Pool ID": _as_text(record.get("pool_code")),
                "Pipeline": _as_text(record.get("pipeline")),
                "Side": side,
                "Reagent Kit": reagent_kit,
                "Samplesheet Match": _samplesheet_match_label(record),
                "Samplesheet": "MGL database",
                "Cluster Count": _as_number(record.get("cluster_count")),
                "Cluster Count Pf": _as_number(record.get("cluster_count_pf")),
                "Error Rate": _as_number(record.get("error_rate")),
                "First Cycle Intensity": _as_number(record.get("first_cycle_intensity")),
                "% >= Q30": _as_number(record.get("percent_gt_q30")),
                "% Occupied": _as_number(record.get("percent_occupied")),
                "Projected Yield G": _as_number(record.get("projected_yield_g")),
                "Yield G": _as_number(record.get("yield_g")),
                "Reads": _as_number(record.get("reads")),
                "% Read Pf": _as_pf_percent(record.get("reads_pf"), record.get("reads")),
                "% Aligned": _as_number(record.get("percent_aligned")),
            }
        )

    df = pd.DataFrame(rows, columns=TRENDA_COLUMNS)
    if machine_filter and not df.empty:
        expected = machine_filter.strip().lower()
        df = df[df["Machine"].astype(str).str.lower() == expected].copy()
    if not df.empty and "Date" in df.columns:
        df = df.sort_values(by="Date", ascending=True, na_position="last")
    return df


def export_trenda_csv_from_mgl(
    output_csv: str | Path,
    *,
    total_summary_csv: str | Path | None = None,
) -> Path:
    """Query MGL's database and write TrendA's ``cleaned_file.csv``.

    ``total_summary_csv`` is optional compatibility output for people used to
    seeing the old two-stage TrendA CSV pipeline.
    """
    from app.db import SessionLocal

    output_path = Path(output_csv)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    db = SessionLocal()
    try:
        rows = db.execute(text(MGL_TRENDA_SQL)).mappings().all()
        machine_filter = _machine_filter_from_env()
        df = build_trenda_dataframe(rows, machine_filter=machine_filter)
        df.to_csv(output_path, index=False)
        if total_summary_csv is not None:
            total_path = Path(total_summary_csv)
            total_path.parent.mkdir(parents=True, exist_ok=True)
            df.to_csv(total_path, index=False)
    finally:
        db.close()

    machine_note = _machine_filter_from_env() or "all machines"
    print(f"1. Exported {len(df)} MGL run rows ({machine_note}) to {output_path}")
    return output_path
