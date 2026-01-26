"""
Import a samplesheet CSV and upsert pool, run(s), and samples so the run appears on the Pool page.

Samplesheet format (columns observed; extra columns are ignored):
- proj_id, pool_id: pool code (use --pool to override)
- run_id: run name (required per row)
- samp_id: molecular sample id
- samp_name: NGS sample name (used to match MultiQC samples later)
- vpanel: optional panel short name; if a single distinct panel is found for a run, the run will be linked to it
- tumour_type, tumour_content: optional

Usage:
  export DATABASE_URL=postgresql:///mdx?host=/tmp
  python -m scripts.import_samplesheet --file /path/to/samplesheet.csv --pool Pool_1234

If --pool is omitted, the script derives pool code from the first row's pool_id or proj_id.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
import csv
from typing import Iterable

from sqlalchemy import create_engine, text


def _load_env() -> None:
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except Exception:
        pass


def _normalize(url: str) -> str:
    return "postgresql+psycopg://" + url[len("postgresql://") :] if url.startswith("postgresql://") else url


def parse_samplesheet(path: Path) -> list[dict]:
    # Normalize headers and handle UTF-8 BOM + comments
    def norm_key(k: str) -> str:
        k0 = (k or "").strip().lower().replace(" ", "_")
        mapping = {
            "run": "run_id",
            "runid": "run_id",
            "run_name": "run_id",
            "run_id": "run_id",
            "pool": "pool_id",
            "proj": "proj_id",
            "project": "proj_id",
            "project_id": "proj_id",
            "samp_id": "samp_id",
            "sample_id": "samp_id",
            "sampname": "samp_name",
            "samp_name": "samp_name",
            "sample_name": "samp_name",
            "tumour_content": "tumour_content",
            "tumor_content": "tumour_content",
            "tumour_type": "tumour_type",
            "tumor_type": "tumour_type",
            "vpanel": "vpanel",
        }
        return mapping.get(k0, k0)

    rows: list[dict] = []
    with path.open("r", newline="", encoding="utf-8-sig") as fh:
        class NoComment:
            def __init__(self, f):
                self.f = f
            def __iter__(self):
                for line in self.f:
                    s = line.lstrip()
                    # Ignore any leading comment/metadata lines beginning with '#', and blank lines
                    if not s or s.startswith("#"):
                        continue
                    yield line
        rdr = csv.DictReader(NoComment(fh))
        for r in rdr:
            nr: dict[str, str] = {}
            for k, v in r.items():
                nr[norm_key(k)] = v
            rows.append(nr)
    if not rows:
        raise SystemExit("Samplesheet is empty or unreadable")
    return rows


def main() -> None:
    _load_env()
    p = argparse.ArgumentParser(description="Import a samplesheet into MarsGenLab")
    p.add_argument("--file", required=True, help="Path to samplesheet CSV")
    p.add_argument("--pool", help="Pool code to create/use (defaults to pool_id/proj_id in CSV)")
    p.add_argument("--pool-name", help="Optional pool display name")
    p.add_argument("--pipeline", default="demo", help="Run pipeline label")
    args = p.parse_args()

    db_url = os.getenv("DATABASE_URL", "postgresql:///mdx?host=/tmp")
    engine = create_engine(_normalize(db_url), connect_args={"options": "-c search_path=mdx,public"}, pool_pre_ping=True)

    sheet = Path(args.file)
    if not sheet.exists():
        raise SystemExit(f"Samplesheet not found: {sheet}")
    rows = parse_samplesheet(sheet)

    # Resolve pool code
    pool_code = args.pool or rows[0].get("pool_id") or rows[0].get("proj_id")
    if not pool_code:
        raise SystemExit("Unable to determine pool code; pass --pool or include pool_id/proj_id column")

    # Determine runs in the file
    run_names = sorted({r.get("run_id") for r in rows if r.get("run_id")})
    if not run_names:
        raise SystemExit("No run_id values found in samplesheet")

    with engine.begin() as conn:
        # Ensure pool
        pool_id = conn.execute(
            text("INSERT INTO pools (pool_code, name) VALUES (:c, :n) ON CONFLICT (pool_code) DO NOTHING RETURNING id"),
            {"c": pool_code, "n": args.pool_name or pool_code},
        ).scalar()
        if pool_id is None:
            pool_id = conn.execute(text("SELECT id FROM pools WHERE pool_code=:c"), {"c": pool_code}).scalar_one()

        # Ensure panels present (collect distinct vpanel values)
        panels: dict[str, int] = {}
        distinct_panels = sorted({r.get("vpanel") for r in rows if r.get("vpanel")})
        for vp in distinct_panels:
            pid = conn.execute(
                text("INSERT INTO panels (ngs_panel, name) VALUES (:p,:p) ON CONFLICT (ngs_panel) DO NOTHING RETURNING id"),
                {"p": vp},
            ).scalar()
            if pid is None:
                pid = conn.execute(text("SELECT id FROM panels WHERE ngs_panel=:p"), {"p": vp}).scalar_one()
            panels[vp] = int(pid)

        # Create runs; for each run, if a single distinct panel is present in its subset, set panel_id, else NULL
        run_ids: dict[str, int] = {}
        for rn in run_names:
            rrows = [r for r in rows if r.get("run_id") == rn]
            sub_panels = sorted({r.get("vpanel") for r in rrows if r.get("vpanel")})
            panel_id = None
            if len(sub_panels) == 1:
                panel_id = panels.get(sub_panels[0])
            rid = conn.execute(
                text(
                    """
                    INSERT INTO runs (run_name, set_up_date, pool_id, pipeline, panel_id, analysed)
                    VALUES (:r, NOW(), :pool, :pipe, :panel, TRUE)
                    ON CONFLICT (run_name) DO NOTHING
                    RETURNING id
                    """
                ),
                {"r": rn, "pool": pool_id, "pipe": args.pipeline, "panel": panel_id},
            ).scalar()
            if rid is None:
                rid = conn.execute(text("SELECT id FROM runs WHERE run_name=:r"), {"r": rn}).scalar_one()
            # Update pool's canonical run_folder_id to this run (latest in file)
            conn.execute(text("UPDATE pools SET run_folder_id=:rf WHERE id=:pid AND (run_folder_id IS DISTINCT FROM :rf)"), {"rf": rn, "pid": int(pool_id)})
            run_ids[rn] = int(rid)

        # Insert samples for each row
        inserted = 0
        for r in rows:
            rn = r.get("run_id")
            rid = run_ids.get(rn)
            if not rid:
                continue
            msid = r.get("samp_id")
            ngs = r.get("samp_name") or msid
            is_external = False
            for s in (msid, ngs):
                if s and ("-25LM-" in s or "-25S" in s):
                    is_external = True
                    break
            tumour_type = r.get("tumour_type") or None
            tc = None
            try:
                tc_raw = r.get("tumour_content")
                tc = float(tc_raw) if tc_raw not in (None, "") else None
            except Exception:
                tc = None

            # Avoid duplicates: check by (run_id, ngs_sample_name)
            exists = conn.execute(
                text("SELECT 1 FROM samples WHERE run_id=:run AND ngs_sample_name=:ngs LIMIT 1"),
                {"run": rid, "ngs": ngs},
            ).first()
            if exists:
                continue

            conn.execute(
                text(
                    """
                    INSERT INTO samples (
                      run_id, pool_id, molecular_sample_id, ngs_sample_name, sample_name_t,
                      tumour_type, tumour_content, external, status, analysed, vpanel, target_bed, metadata
                    ) VALUES (:run, :pool, :msid, :ngs, :ngs, :tt, :tc, :external, 'processing', TRUE, :vpanel, :tbed, '{}'::jsonb)
                    """
                ),
                {
                    "run": rid,
                    "pool": pool_id,
                    "msid": msid,
                    "ngs": ngs,
                    "tt": tumour_type,
                    "tc": tc,
                    "external": is_external,
                    "vpanel": r.get("vpanel") or None,
                    "tbed": r.get("target_bed") or None,
                },
            )
            inserted += 1

    print(f"Imported pool {pool_code} with {len(run_names)} run(s); inserted {inserted} new sample(s).")


if __name__ == "__main__":
    main()
