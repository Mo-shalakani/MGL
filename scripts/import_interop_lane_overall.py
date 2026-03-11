"""
Compute per-lane InterOp aggregates (lane overall) from a run folder and upsert to DB.

Aggregation rules per lane (requested):
  - Cluster Count: mean
  - Density: mean
  - Error Rate: mean
  - % >= Q30: mean
  - Projected Yield G: max
  - Reads: max
  - Reads Pf: max
  - % Aligned: mean
  - % Pf: mean

Notes
- We persist mapped metrics to mdx.interop_lane_metrics columns where available.
  - cluster_count, error_rate, percent_gt_q30, projected_yield_g, reads, reads_pf, percent_aligned
  - Density, % Pf, and occupied lower/upper limits are stored under extras JSON.

CLI example (Docker dev):
  docker compose exec app python -m scripts.import_interop_lane_overall \
    --root /data/runs --run 20251114_LH00575_0126_A22FYHKLT1
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
from typing import Any, Dict

import pandas as pd
from sqlalchemy import create_engine, text


C_MAP = {
    "Cluster Count": "cluster_count",
    "Error Rate": "error_rate",
    "% >= Q30": "percent_gt_q30",
    "Projected Yield G": "projected_yield_g",
    "Reads": "reads",
    "Reads Pf": "reads_pf",
    "% Aligned": "percent_aligned",
}


def _norm_url(url: str) -> str:
    return "postgresql+psycopg://" + url[len("postgresql://") :] if url.startswith("postgresql://") else url


def _json_dumps(obj: Any) -> str:
    import json, math
    def san(x: Any) -> Any:
        if isinstance(x, float):
            return x if math.isfinite(x) else None
        if isinstance(x, dict):
            return {k: san(v) for k, v in x.items()}
        if isinstance(x, list):
            return [san(v) for v in x]
        if isinstance(x, str) and x.lower() in ("nan","inf","infinity","+inf","+infinity","-inf","-infinity"):
            return None
        return x
    return json.dumps(san(obj), separators=(",", ":"), allow_nan=False)


def _norm_level(level: str) -> str:
    mapping = {
        "lane": "Lane",
        "total": "Total",
        "read": "Read",
        "nonindex": "NonIndex",
        "surface": "Surface",
    }
    return mapping.get(level.lower(), level)


def compute_lane_overall(run_path: Path) -> pd.DataFrame:
    from interop import read, summary
    rm = read(str(run_path))
    # The interop.summary API is case-sensitive for level names; normalize to TitleCase
    df = pd.DataFrame(summary(rm, level=_norm_level("lane")))
    if "Lane" not in df.columns:
        raise SystemExit("Expected 'Lane' column in InterOp lane summary")
    agg = {
        "Cluster Count": "mean",
        "Cluster Count Pf": "mean",
        "Density": "mean",
        "Error Rate": "mean",
        "First Cycle Intensity": "mean",
        "% >= Q30": "mean",
        "% Occupancy Proxy": "mean",
        "% Occupied": "mean",
        "Projected Yield G": "max",
        "Yield G": "max",
        "Reads": "max",
        "Reads Pf": "max",
        "% Aligned": "mean",
        "% Pf": "mean",
    }
    # Filter to found columns
    agg = {k: v for k, v in agg.items() if k in df.columns}
    grouped = df.groupby("Lane", as_index=False).agg(agg)
    if "% Occupied" in df.columns:
        occupied_limits = (
            df.groupby("Lane", as_index=False)["% Occupied"]
            .agg(percent_occupied_lower_limit="min", percent_occupied_upper_limit="max")
        )
        grouped = grouped.merge(occupied_limits, on="Lane", how="left")
    return grouped


def upsert_lane_overall(engine, run_folder: str, df: pd.DataFrame, pool_code: str | None = None) -> Dict[str, int]:
    with engine.begin() as conn:
        pool_id = None
        if pool_code:
            pool_id = conn.execute(
                text("INSERT INTO mdx.pools (pool_code, name) VALUES (:c,:n) ON CONFLICT (pool_code) DO NOTHING RETURNING id"),
                {"c": pool_code, "n": pool_code},
            ).scalar()
            if pool_id is None:
                pool_id = conn.execute(text("SELECT id FROM mdx.pools WHERE pool_code=:c"), {"c": pool_code}).scalar_one()
            pool_id = int(pool_id)

        rid = conn.execute(
            text("INSERT INTO mdx.runs (run_name, pool_id, analysed) VALUES (:r, :pool, TRUE) ON CONFLICT (run_name) DO NOTHING RETURNING id"),
            {"r": run_folder, "pool": pool_id},
        ).scalar()
        if rid is None:
            rid = conn.execute(text("SELECT id FROM mdx.runs WHERE run_name=:r"), {"r": run_folder}).scalar_one()
        if pool_id is not None:
            conn.execute(text("UPDATE mdx.runs SET pool_id=:p WHERE run_name=:r AND (pool_id IS DISTINCT FROM :p)"), {"p": pool_id, "r": run_folder})
            # Denormalized pointer on pool to this run folder
            conn.execute(text("UPDATE mdx.pools SET run_folder_id=:rf WHERE id=:pid AND (run_folder_id IS DISTINCT FROM :rf)"), {"rf": run_folder, "pid": pool_id})
        rows = 0
        for _, row in df.iterrows():
            lane = int(row["Lane"]) if "Lane" in row else None
            if not lane:
                continue
            reads = float(row["Reads"]) if "Reads" in row else None
            reads_pf = float(row["Reads Pf"]) if "Reads Pf" in row else None
            percent_pf = float(row["% Pf"]) if "% Pf" in row else None
            if percent_pf is None and reads is not None and reads_pf is not None and reads > 0:
                percent_pf = (reads_pf / reads) * 100.0
            payload: Dict[str, Any] = {
                "run_id": int(rid),
                "run_folder": run_folder,
                "lane": lane,
                "cluster_count": float(row["Cluster Count"]) if "Cluster Count" in row else None,
                "cluster_count_pf": float(row["Cluster Count Pf"]) if "Cluster Count Pf" in row else None,
                "error_rate": float(row["Error Rate"]) if "Error Rate" in row else None,
                "first_cycle_intensity": float(row["First Cycle Intensity"]) if "First Cycle Intensity" in row else None,
                "percent_gt_q30": float(row["% >= Q30"]) if "% >= Q30" in row else None,
                "percent_occupancy_proxy": float(row["% Occupancy Proxy"]) if "% Occupancy Proxy" in row else None,
                "percent_occupied": float(row["% Occupied"]) if "% Occupied" in row else None,
                "projected_yield_g": float(row["Projected Yield G"]) if "Projected Yield G" in row else None,
                "yield_g": float(row["Yield G"]) if "Yield G" in row else None,
                "reads": reads,
                "reads_pf": reads_pf,
                "percent_aligned": float(row["% Aligned"]) if "% Aligned" in row else None,
                "extras": _json_dumps({
                    "density": float(row["Density"]) if "Density" in row else None,
                    "density_pf": float(row["Density Pf"]) if "Density Pf" in row else None,
                    "percent_pf": percent_pf,
                    "percent_occupied_lower_limit": float(row["percent_occupied_lower_limit"]) if "percent_occupied_lower_limit" in row else None,
                    "percent_occupied_upper_limit": float(row["percent_occupied_upper_limit"]) if "percent_occupied_upper_limit" in row else None,
                }),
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
                      yield_g=EXCLUDED.yield_g,
                      extras=COALESCE(mdx.interop_lane_metrics.extras, '{}'::jsonb) || EXCLUDED.extras
                    """
                ),
                payload,
            )
            rows += 1
    return {"lanes_upserted": rows}


def main() -> None:
    p = argparse.ArgumentParser(description="Import InterOp per-lane overall aggregates")
    p.add_argument("--root", default=os.getenv("INTEROP_ROOT", "runs"), help="Root directory containing run folders")
    p.add_argument("--run", required=True, help="Run folder name")
    p.add_argument("--pool-code", help="Pool code to associate with this run (creates if missing)")
    args = p.parse_args()

    db_url = _norm_url(os.getenv("DATABASE_URL", "postgresql:///mdx?host=/tmp"))
    engine = create_engine(db_url, pool_pre_ping=True, connect_args={"options": "-c search_path=mdx,public"})

    run_path = Path(args.root) / args.run
    if not run_path.exists():
        raise SystemExit(f"Run folder not found: {run_path}")

    df = compute_lane_overall(run_path)
    res = upsert_lane_overall(engine, args.run, df, pool_code=args.pool_code)
    print({"run_folder": args.run, **res})


if __name__ == "__main__":
    main()
