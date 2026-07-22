"""
Import Illumina InterOp run metrics into Postgres.

Teaching note:
- We store a single summary row per run folder, and per-lane rows for each lane.
- Extraction uses interop v1.5.0. Metric names/methods can vary by version, so we
  defensively attempt multiple getters and capture unknowns under `extras` JSON.

Usage (Docker dev):
  export DATABASE_URL=postgresql+psycopg://mdx:mdx@db:5432/mdx
  python -m scripts.import_interop --root /data/runs --run 20251114_LH00575_0126_A22FYHKLT1

Usage (host):
  export DATABASE_URL=postgresql:///mdx?host=/tmp
  python -m scripts.import_interop --root runs --run 20251114_LH00575_0126_A22FYHKLT1
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
from typing import Any, Dict, Iterable

from sqlalchemy import create_engine, text
import json

from app.services.run_parameters import parse_reagent_kit_for_run


METRICS = [
    "cluster_count",
    "cluster_count_pf",
    "error_rate",
    "first_cycle_intensity",
    "percent_aligned",
    "percent_gt_q30",
    "percent_occupancy_proxy",
    "percent_occupied",
    "projected_yield_g",
    "reads",
    "reads_pf",
    "yield_g",
]
EXTRA_METRICS = [
    "density",
    "density_pf",
    "percent_pf",
    "tile_count",
    "phasing",
    "phasing_offset",
    "phasing_slope",
    "prephasing",
    "prephasing_offset",
    "prephasing_slope",
]


def _norm_url(url: str) -> str:
    return "postgresql+psycopg://" + url[len("postgresql://") :] if url.startswith("postgresql://") else url


def _call_getter(obj: Any, name: str) -> Any:
    """Attempt to read metric `name` from an InterOp summary object.

    We try the direct attribute if callable, then with a few common variations.
    Returns None if unavailable or on error.
    """
    try_names = [name, name.replace("_pct", "_percent"), name.replace("percent_", "pct_")]
    for nm in try_names:
        val = getattr(obj, nm, None)
        if callable(val):
            try:
                return val()
            except Exception:
                continue
    return None


def _extract_summary(summary_obj: Any) -> tuple[Dict[str, Any], Dict[str, Any]]:
    data: Dict[str, Any] = {}
    extras: Dict[str, Any] = {}
    for m in METRICS:
        v = _call_getter(summary_obj, m)
        data[m] = v
    for m in EXTRA_METRICS:
        v = _call_getter(summary_obj, m)
        if v is not None:
            extras[m] = v
    if extras.get("percent_pf") is None:
        try:
            reads = float(data.get("reads")) if data.get("reads") is not None else None
            reads_pf = float(data.get("reads_pf")) if data.get("reads_pf") is not None else None
            if reads is not None and reads_pf is not None and reads > 0:
                extras["percent_pf"] = (reads_pf / reads) * 100.0
        except Exception:
            pass
    return data, extras


def _json_dumps(obj: Any) -> str:
    """Safe JSON dump for PostgreSQL jsonb (no NaN/Inf)."""
    def sanitize(x: Any) -> Any:
        import math
        if isinstance(x, float):
            return x if math.isfinite(x) else None
        if isinstance(x, dict):
            return {k: sanitize(v) for k, v in x.items()}
        if isinstance(x, list):
            return [sanitize(v) for v in x]
        if isinstance(x, str) and x.lower() in ("nan","inf","infinity","+inf","+infinity","-inf","-infinity"):
            return None
        return x
    return json.dumps(sanitize(obj), separators=(",", ":"), allow_nan=False)


def _ensure_pool(conn, pool_code: str | None) -> int | None:
    if not pool_code:
        return None
    pid = conn.execute(
        text("INSERT INTO mdx.pools (pool_code, name) VALUES (:c, :n) ON CONFLICT (pool_code) DO NOTHING RETURNING id"),
        {"c": pool_code, "n": pool_code},
    ).scalar()
    if pid is None:
        pid = conn.execute(text("SELECT id FROM mdx.pools WHERE pool_code=:c"), {"c": pool_code}).scalar_one()
    return int(pid)


def import_run(root: Path, run_name: str, engine, pool_code: str | None = None) -> Dict[str, Any]:
    from interop import py_interop_run_metrics, py_interop_summary

    run_path = root / run_name
    if not run_path.exists():
        raise SystemExit(f"Run folder not found: {run_path}")

    rm = py_interop_run_metrics.run_metrics()
    rm.read(str(run_path))
    summary = py_interop_summary.run_summary()
    py_interop_summary.summarize_run_metrics(rm, summary)

    # Find or create runs.run_name
    with engine.begin() as conn:
        pool_id = _ensure_pool(conn, pool_code)
        rid = conn.execute(
            text("INSERT INTO mdx.runs (run_name, pool_id, analysed) VALUES (:r, :pool, TRUE) ON CONFLICT (run_name) DO NOTHING RETURNING id"),
            {"r": run_name, "pool": pool_id},
        ).scalar()
        if rid is None:
            rid = conn.execute(text("SELECT id FROM mdx.runs WHERE run_name=:r"), {"r": run_name}).scalar_one()
        # Ensure pool_id is set for existing runs if provided
        if pool_id is not None:
            conn.execute(text("UPDATE mdx.runs SET pool_id=:p WHERE run_name=:r AND (pool_id IS DISTINCT FROM :p)"), {"p": pool_id, "r": run_name})

        # Update pool.run_folder_id to this run (denormalized pointer)
        if pool_code:
            conn.execute(
                text("UPDATE mdx.pools SET run_folder_id=:rf WHERE pool_code=:pc AND (run_folder_id IS DISTINCT FROM :rf)"),
                {"rf": run_name, "pc": pool_code},
            )

        # Total summary
        total = getattr(summary, "total_summary", None)
        if callable(total):
            total = total()
        sdata, extras = _extract_summary(total if total is not None else summary)
        fields = {**{k: sdata.get(k) for k in METRICS}, "extras": _json_dumps(extras)}
        fields.update({"run_id": int(rid), "run_folder": run_name})
        fields["reagent_kit"] = parse_reagent_kit_for_run(root, run_name)
        # Upsert by run_folder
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
                    reagent_kit=COALESCE(EXCLUDED.reagent_kit, mdx.interop_run_summary.reagent_kit),
                    extras=COALESCE(mdx.interop_run_summary.extras, '{}'::jsonb) || EXCLUDED.extras
                """
            ),
            fields,
        )

        # Per-lane summaries (best-effort; API varies slightly by version)
        lane_count = 0
        try:
            lane_count = int(getattr(summary, "lane_count")())
        except Exception:
            try:
                lane_count = int(summary.size())  # fallback if exposed
            except Exception:
                lane_count = 0

        inserted = 0
        for i in range(lane_count):
            lane_obj = None
            # Try common accessors
            for getter in ("lane_summary", "lane", "by_lane"):
                g = getattr(summary, getter, None)
                if callable(g):
                    try:
                        lane_obj = g(i)
                        break
                    except Exception:
                        continue
            if lane_obj is None:
                continue
            ldata, lextras = _extract_summary(lane_obj)
            lf = {**{k: ldata.get(k) for k in METRICS}, "extras": _json_dumps(lextras)}
            lf.update({"run_id": int(rid), "run_folder": run_name, "lane": i + 1})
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
                lf,
            )
            inserted += 1

    # Verify persisted row counts
    with engine.connect() as conn:
        sum_cnt = conn.execute(text("SELECT COUNT(*) FROM mdx.interop_run_summary WHERE run_folder=:rf"), {"rf": run_name}).scalar_one()
        lane_cnt = conn.execute(text("SELECT COUNT(*) FROM mdx.interop_lane_metrics WHERE run_folder=:rf"), {"rf": run_name}).scalar_one()
    return {"run_folder": run_name, "lanes_detected": lane_count, "summary_rows": int(sum_cnt), "lane_rows": int(lane_cnt)}


def main() -> None:
    p = argparse.ArgumentParser(description="Import Illumina InterOp metrics")
    p.add_argument("--root", default=os.getenv("INTEROP_ROOT", "runs"), help="Root directory containing run folders")
    p.add_argument("--run", nargs="*", help="One or more run folder names to import; if omitted, import all subfolders under --root")
    p.add_argument("--pool-code", help="Pool code to associate with these runs (creates if missing)")
    args = p.parse_args()

    db_url = _norm_url(os.getenv("DATABASE_URL", "postgresql:///mdx?host=/tmp"))
    engine = create_engine(db_url, pool_pre_ping=True, connect_args={"options": "-c search_path=mdx,public"})
    root = Path(args.root)
    if not root.exists():
        raise SystemExit(f"Root not found: {root}")

    runs: list[str]
    if args.run:
        runs = args.run
    else:
        runs = [p.name for p in root.iterdir() if p.is_dir()]
    if not runs:
        print("No run folders under", root)
        return

    for rn in runs:
        print(f"Importing InterOp metrics: {rn}")
        res = import_run(root, rn, engine, pool_code=args.pool_code)
        print("  ->", res)


if __name__ == "__main__":
    main()
