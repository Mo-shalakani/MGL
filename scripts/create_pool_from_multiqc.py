"""
Create a demo pool/run/samples from MultiQC sample IDs.

Usage:
  python -m scripts.create_pool_from_multiqc --path MultiQC_data --pool Pool_3846 --run RUN_P3846

Behavior:
- Reads multiqc_data.json and scans for Sample IDs.
- Creates pool (if missing), run (if missing), and samples for each Sample ID.
- Populates minimal fields: run_id, pool_id, ngs_sample_name (from Sample ID), status=processing.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Iterable, Set

from sqlalchemy import create_engine, text


def main() -> None:
    p = argparse.ArgumentParser(description="Create demo pool from MultiQC sample IDs")
    p.add_argument("--path", required=True, help="Path to MultiQC_data folder containing multiqc_data.json")
    p.add_argument("--pool", default="Pool_3846", help="Pool code to create/use")
    p.add_argument("--run", default="RUN_P3846", help="Run name to create/use")
    p.add_argument("--panel", default="PANEL01", help="Panel short name to create/use")
    args = p.parse_args()

    db_url = os.getenv("DATABASE_URL", "postgresql:///mdx?host=/tmp")
    engine = create_engine(_normalize(db_url), connect_args={"options": "-c search_path=mdx,public"}, pool_pre_ping=True)

    data_path = Path(args.path) / "multiqc_data.json"
    if not data_path.exists():
        raise SystemExit(f"Not found: {data_path}")
    data = json.loads(data_path.read_text())

    sample_ids = discover_sample_ids(data)
    if not sample_ids:
        raise SystemExit("No Sample IDs discovered in multiqc_data.json")
    print(f"Found {len(sample_ids)} sample IDs")

    with engine.begin() as conn:
        # Ensure panel
        panel_id = conn.execute(
            text("INSERT INTO panels (ngs_panel, name) VALUES (:p, :n) ON CONFLICT (ngs_panel) DO NOTHING RETURNING id"),
            {"p": args.panel, "n": f"{args.panel} Panel"},
        ).scalar()
        if panel_id is None:
            panel_id = conn.execute(text("SELECT id FROM panels WHERE ngs_panel=:p"), {"p": args.panel}).scalar_one()

        # Ensure pool
        pool_id = conn.execute(
            text("INSERT INTO pools (pool_code, name) VALUES (:c, :n) ON CONFLICT (pool_code) DO NOTHING RETURNING id"),
            {"c": args.pool, "n": args.pool},
        ).scalar()
        if pool_id is None:
            pool_id = conn.execute(text("SELECT id FROM pools WHERE pool_code=:c"), {"c": args.pool}).scalar_one()

        # Ensure run
        run_id = conn.execute(
            text(
                """
                INSERT INTO runs (run_name, set_up_date, pool_id, pipeline, panel_id, analysed)
                VALUES (:r, NOW(), :pool, 'demo', :panel, TRUE)
                ON CONFLICT (run_name) DO NOTHING
                RETURNING id
                """
            ),
            {"r": args.run, "pool": pool_id, "panel": panel_id},
        ).scalar()
        if run_id is None:
            run_id = conn.execute(text("SELECT id FROM runs WHERE run_name=:r"), {"r": args.run}).scalar_one()

        # Insert samples (idempotent: assume unique (run_id, ngs_sample_name))
        for sid in sorted(sample_ids):
            conn.execute(
                text(
                    """
                    INSERT INTO samples (
                      run_id, pool_id, ngs_sample_name, sample_name_t,
                      status, analysed, metadata
                    ) VALUES (:run, :pool, :name, :name, 'processing', TRUE, '{}'::jsonb)
                    ON CONFLICT DO NOTHING
                    """
                ),
                {"run": run_id, "pool": pool_id, "name": sid},
            )

    print(f"Created/updated pool {args.pool} with run {args.run} and {len(sample_ids)} samples.")


def _normalize(url: str) -> str:
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url[len("postgresql://") :]
    return url


def discover_sample_ids(obj: Any) -> Set[str]:
    """Heuristically discover sample IDs from MultiQC JSON.

    Strategy:
    - If encountering list of dicts having key 'Sample'/'sample', collect values.
    - If encountering dicts keyed by sample IDs mapping to dict metrics, collect keys if values are dict.
    - Traverse the entire document; return a set of strings.
    """
    samples: set[str] = set()

    def walk(x: Any):
        if isinstance(x, dict):
            # Detect row with explicit Sample column
            if ("Sample" in x or "sample" in x) and isinstance(x.get("Sample") or x.get("sample"), str):
                val = x.get("Sample") or x.get("sample")
                samples.add(str(val))
            # Detect dict keyed by sample id
            complex_values = [v for v in x.values() if isinstance(v, (dict, list))]
            if complex_values and all(isinstance(k, str) for k in x.keys()):
                # Some modules use { sample_id: { metric: value, ... } }
                for k, v in x.items():
                    if isinstance(v, dict) and likely_sample_id(k):
                        samples.add(k)
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)

    walk(obj)
    return samples


def likely_sample_id(s: str) -> bool:
    # Heuristic: contains a dash and digits; adjust as needed
    return any(ch.isdigit() for ch in s) and ("-" in s or "_" in s)


if __name__ == "__main__":
    main()

