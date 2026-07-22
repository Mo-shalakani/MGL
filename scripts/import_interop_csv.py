"""
Import InterOp CSV summaries (lane-level and total) into Postgres.

Inputs
- Lane-level CSV generated from:
    from interop import read, summary
    rm = read(run_folder)
    df_run = pd.DataFrame(summary(rm, level="lane"))
- Total summary CSV generated from:
    df_total = pd.DataFrame(summary(rm, level="total"))

CLI
  export DATABASE_URL=postgresql+psycopg://mdx:mdx@db:5432/mdx
  python -m scripts.import_interop_csv \
    --run-folder 20251114_LH00575_0126_A22FYHKLT1 \
    --lane-file /path/to/runfolder.csv \
    --total-file /path/to/runfolder_total_summary.csv

Behavior
- Upserts mdx.interop_run_summary by run_folder.
- Upserts mdx.interop_lane_metrics by (run_folder, lane).
- Creates mdx.runs row if missing (run_name == run_folder).
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
from typing import Any, Dict, List
import csv

from sqlalchemy import create_engine, text

from app.services.run_parameters import parse_reagent_kit_for_run, parse_reagent_kit_from_run_parameters


CSV_TO_DB = {
    "Cluster Count": "cluster_count",
    "Cluster Count Pf": "cluster_count_pf",
    "Error Rate": "error_rate",
    "First Cycle Intensity": "first_cycle_intensity",
    "% Aligned": "percent_aligned",
    "% >= Q30": "percent_gt_q30",
    "% Occupancy Proxy": "percent_occupancy_proxy",
    "% Occupied": "percent_occupied",
    "Projected Yield G": "projected_yield_g",
    "Reads": "reads",
    "Reads Pf": "reads_pf",
    "Yield G": "yield_g",
}


def _norm_url(url: str) -> str:
    return "postgresql+psycopg://" + url[len("postgresql://") :] if url.startswith("postgresql://") else url


def _read_csv_rows(path: Path) -> List[Dict[str, Any]]:
    with path.open("r", newline="") as fh:
        rdr = csv.DictReader(fh)
        return [row for row in rdr]


def _to_float(x: Any) -> Any:
    try:
        if x is None:
            return None
        s = str(x).strip()
        if s == "" or s.lower() in {"nan", "inf", "infinity", "+inf", "+infinity", "-inf", "-infinity"}:
            return None
        return float(s)
    except Exception:
        return None


def import_lanes(conn, run_folder: str, lane_rows: List[Dict[str, Any]], run_id: int) -> int:
    # Some CSVs have multiple rows per lane (per read). Collapse to one row per lane by picking
    # the first non-empty value for each metric.
    by_lane: Dict[int, Dict[str, Any]] = {}
    for r in lane_rows:
        lane_str = r.get("Lane") or r.get("lane")
        if lane_str is None:
            continue
        try:
            lane = int(float(lane_str))
        except Exception:
            continue
        dest = by_lane.setdefault(lane, {})
        for csv_key, db_key in CSV_TO_DB.items():
            val = r.get(csv_key)
            if dest.get(db_key) is None:
                dest[db_key] = _to_float(val)

    inserted = 0
    for lane, vals in sorted(by_lane.items()):
        payload = {
            "run_id": run_id,
            "run_folder": run_folder,
            "lane": lane,
            **{k: vals.get(k) for k in CSV_TO_DB.values()},
            "extras": "{}",
        }
        conn.execute(
            text(
                """
                INSERT INTO mdx.interop_lane_metrics (
                  run_id, run_folder, lane, cluster_count, cluster_count_pf, error_rate, first_cycle_intensity,
                  percent_aligned, percent_gt_q30, percent_occupancy_proxy, percent_occupied, projected_yield_g,
                  reads, reads_pf, yield_g, extras
                ) VALUES (
                  :run_id, :run_folder, :lane, :cluster_count, :cluster_count_pf, :error_rate, :first_cycle_intensity,
                  :percent_aligned, :percent_gt_q30, :percent_occupancy_proxy, :percent_occupied, :projected_yield_g,
                  :reads, :reads_pf, :yield_g, CAST(:extras AS jsonb)
                )
                ON CONFLICT (run_folder, lane) DO UPDATE SET
                  run_id=EXCLUDED.run_id,
                  cluster_count=EXCLUDED.cluster_count,
                  cluster_count_pf=EXCLUDED.cluster_count_pf,
                  error_rate=EXCLUDED.error_rate,
                  first_cycle_intensity=EXCLUDED.first_cycle_intensity,
                  percent_aligned=EXCLUDED.percent_aligned,
                  percent_gt_q30=EXCLUDED.percent_gt_q30,
                  percent_occupancy_proxy=EXCLUDED.percent_occupancy_proxy,
                  percent_occupied=EXCLUDED.percent_occupied,
                  projected_yield_g=EXCLUDED.projected_yield_g,
                  reads=EXCLUDED.reads,
                  reads_pf=EXCLUDED.reads_pf,
                  yield_g=EXCLUDED.yield_g
                """
            ),
            payload,
        )
        inserted += 1
    return inserted


def import_total(conn, run_folder: str, total_rows: List[Dict[str, Any]], run_id: int, reagent_kit: str | None = None) -> int:
    if not total_rows:
        return 0
    r = total_rows[0]
    payload = {
        "run_id": run_id,
        "run_folder": run_folder,
        **{dbk: _to_float(r.get(csvk)) for csvk, dbk in CSV_TO_DB.items()},
        "reagent_kit": reagent_kit,
        "extras": "{}",
    }
    conn.execute(
        text(
            """
            INSERT INTO mdx.interop_run_summary (
              run_id, run_folder, cluster_count, cluster_count_pf, error_rate, first_cycle_intensity,
              percent_aligned, percent_gt_q30, percent_occupancy_proxy, percent_occupied,
              projected_yield_g, reads, reads_pf, yield_g, reagent_kit, extras
            ) VALUES (
              :run_id, :run_folder, :cluster_count, :cluster_count_pf, :error_rate, :first_cycle_intensity,
              :percent_aligned, :percent_gt_q30, :percent_occupancy_proxy, :percent_occupied,
              :projected_yield_g, :reads, :reads_pf, :yield_g, :reagent_kit, CAST(:extras AS jsonb)
            )
            ON CONFLICT (run_folder) DO UPDATE SET
              run_id=EXCLUDED.run_id,
              cluster_count=EXCLUDED.cluster_count,
              cluster_count_pf=EXCLUDED.cluster_count_pf,
              error_rate=EXCLUDED.error_rate,
              first_cycle_intensity=EXCLUDED.first_cycle_intensity,
              percent_aligned=EXCLUDED.percent_aligned,
              percent_gt_q30=EXCLUDED.percent_gt_q30,
              percent_occupancy_proxy=EXCLUDED.percent_occupancy_proxy,
              percent_occupied=EXCLUDED.percent_occupied,
              projected_yield_g=EXCLUDED.projected_yield_g,
              reads=EXCLUDED.reads,
              reads_pf=EXCLUDED.reads_pf,
              yield_g=EXCLUDED.yield_g,
              reagent_kit=COALESCE(EXCLUDED.reagent_kit, mdx.interop_run_summary.reagent_kit)
            """
        ),
        payload,
    )
    return 1


def main() -> None:
    p = argparse.ArgumentParser(description="Import InterOp CSV summaries (lane + total)")
    p.add_argument("--run-folder", required=True, help="Run folder ID (unique key)")
    p.add_argument("--lane-file", required=True, help="Path to lane-level CSV (df of summary(..., level='lane'))")
    p.add_argument("--total-file", help="Path to total summary CSV (df of summary(..., level='total'))")
    p.add_argument("--pool-code", help="Pool code to associate with this run (creates if missing)")
    p.add_argument("--root", default=os.getenv("INTEROP_ROOT") or os.getenv("RUNS_WATCH_ROOT") or "/data/runs", help="Run folders root for RunParameters.xml reagent parsing")
    p.add_argument("--run-parameters-file", help="Explicit RunParameters.xml path for reagent parsing")
    args = p.parse_args()

    db_url = _norm_url(os.getenv("DATABASE_URL", "postgresql:///mdx?host=/tmp"))
    engine = create_engine(db_url, pool_pre_ping=True, connect_args={"options": "-c search_path=mdx,public"})

    lane_path = Path(args.lane_file)
    total_path = Path(args.total_file) if args.total_file else None
    if not lane_path.exists():
        raise SystemExit(f"Lane CSV not found: {lane_path}")
    if total_path and not total_path.exists():
        raise SystemExit(f"Total CSV not found: {total_path}")

    lanes = _read_csv_rows(lane_path)
    totals = _read_csv_rows(total_path) if total_path else []

    with engine.begin() as conn:
        pool_id = None
        if args.pool_code:
            pool_id = conn.execute(
                text("INSERT INTO mdx.pools (pool_code, name) VALUES (:c,:n) ON CONFLICT (pool_code) DO NOTHING RETURNING id"),
                {"c": args.pool_code, "n": args.pool_code},
            ).scalar()
            if pool_id is None:
                pool_id = conn.execute(text("SELECT id FROM mdx.pools WHERE pool_code=:c"), {"c": args.pool_code}).scalar_one()
            pool_id = int(pool_id)
        rid = conn.execute(
            text("INSERT INTO mdx.runs (run_name, pool_id, analysed) VALUES (:r, :pool, TRUE) ON CONFLICT (run_name) DO NOTHING RETURNING id"),
            {"r": args.run_folder, "pool": pool_id},
        ).scalar()
        if rid is None:
            rid = conn.execute(text("SELECT id FROM mdx.runs WHERE run_name=:r"), {"r": args.run_folder}).scalar_one()
        if pool_id is not None:
            conn.execute(text("UPDATE mdx.runs SET pool_id=:p WHERE run_name=:r AND (pool_id IS DISTINCT FROM :p)"), {"p": pool_id, "r": args.run_folder})
            conn.execute(text("UPDATE mdx.pools SET run_folder_id=:rf WHERE id=:pid AND (run_folder_id IS DISTINCT FROM :rf)"), {"rf": args.run_folder, "pid": pool_id})

        reagent_kit = (
            parse_reagent_kit_from_run_parameters(Path(args.run_parameters_file))
            if args.run_parameters_file
            else parse_reagent_kit_for_run(Path(args.root), args.run_folder)
        )
        lanes_upserted = import_lanes(conn, args.run_folder, lanes, int(rid))
        totals_upserted = import_total(conn, args.run_folder, totals, int(rid), reagent_kit)

    print({
        "run_folder": args.run_folder,
        "lanes_rows_in": len(lanes),
        "lanes_upserted": lanes_upserted,
        "total_rows_in": len(totals),
        "total_upserted": totals_upserted,
        "reagent_kit": reagent_kit,
    })


if __name__ == "__main__":
    main()
