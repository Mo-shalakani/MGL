#!/usr/bin/env python3
from __future__ import annotations
"""
Generate technical reports for a pool by invoking an Apptainer/Singularity
container that runs the R renderer. Intended to be executed on the server
that has Apptainer/Singularity installed.

Usage:
  ./generate_technical_reports.py POOL_ID

Behavior:
- Connects to the MarsGenLab database using DATABASE_URL.
- Selects samples in the pool marked as "technical" (samples.external = TRUE).
- For each sample, derives identifiers and invokes:

    apptainer exec -B /mnt/:/mnt/ \
      /mnt/data/7.resources/software/containers/tech-report/tech-report_v1.0.sif \
      /mnt/software/5.git_repos/tech-report/render_report.R \
      --sampleID <SAMP_ID> \
      --gatkgrp <SAMP_ID> \
      --pool <POOL> \
      --panel <PANEL> \
      --vpanel <VPANEL> \
      --filename <SAMP_ID>

Configuration via environment variables (server-side):
- DATABASE_URL        (required)  e.g., postgresql://user:pass@host:5432/mdx
- APPTAINER_BIN       default: apptainer (or singularity)
- APPTAINER_BIND      default: /mnt/:/mnt/
- TECH_SIF_PATH       default: /mnt/data/7.resources/software/containers/tech-report/tech-report_v1.0.sif
- TECH_R_SCRIPT       default: /mnt/software/5.git_repos/tech-report/render_report.R
- DRY_RUN             if set, print commands but do not execute

Exit codes:
  0  all invocations succeeded
  1  some invocations failed (details printed)
  64 usage error
  66 missing DB URL
"""

import os
import shlex
import subprocess
import sys
from pathlib import Path
import json as _json


def _e(name: str, default: str | None = None) -> str:
    v = os.getenv(name)
    return v if v is not None else (default or "")


def main() -> int:
    if len(sys.argv) < 2:
        print("Usage: generate_technical_reports.py POOL_ID", file=sys.stderr)
        return 64
    pool = sys.argv[1].strip()
    if not pool:
        print("POOL_ID is required", file=sys.stderr)
        return 64

    db_url = _e("DATABASE_URL")
    if not db_url:
        print("ERROR: DATABASE_URL must be set", file=sys.stderr)
        return 66

    # Normalize DB URL to SQLAlchemy psycopg driver if needed
    if db_url.startswith("postgresql://") and "+" not in db_url.split("://", 1)[1]:
        db_url = "postgresql+psycopg://" + db_url[len("postgresql://") :]

    try:
        from sqlalchemy import create_engine, text
    except Exception as e:
        print(f"ERROR: SQLAlchemy not available: {e}", file=sys.stderr)
        return 66

    engine = create_engine(db_url)

    # Resolve pool id for audit association
    pool_id = None
    with engine.begin() as conn:
        row = conn.execute(text("SELECT id FROM mdx.pools WHERE pool_code = :pool"), {"pool": pool}).mappings().first()
        if row:
            pool_id = int(row["id"])

    # Resolve technical samples for this pool with vpanel info
    sql = (
        """
        SELECT s.id, s.molecular_sample_id, s.ngs_sample_name, s.target_bed,
               s.vpanel AS vpanel_text, s.vpanel_id, vp.name AS vp_name, vp.version AS vp_version
        FROM mdx.samples s
        LEFT JOIN mdx.vpanels vp ON vp.id = s.vpanel_id
        JOIN mdx.pools p ON p.id = s.pool_id
        WHERE p.pool_code = :pool AND s.external = TRUE
        ORDER BY s.id
        """
    )

    rows: list[dict]
    with engine.begin() as conn:
        rows = [dict(r._mapping) for r in conn.execute(text(sql), {"pool": pool}).all()]

    if not rows:
        print(f"No technical samples found for {pool}")
        return 0

    apptainer = _e("APPTAINER_BIN", "apptainer")
    bind = _e("APPTAINER_BIND", "/mnt/:/mnt/")
    sif = _e(
        "TECH_SIF_PATH",
        "/mnt/data/7.resources/software/containers/tech-report/tech-report_v1.0.sif",
    )
    rscript = _e("TECH_R_SCRIPT", "/mnt/software/5.git_repos/tech-report/render_report.R")
    dry = bool(_e("DRY_RUN", ""))

    def choose_sid(r: dict) -> str:
        return (
            (r.get("molecular_sample_id") or "").strip()
            or (r.get("ngs_sample_name") or "").strip()
            or str(r.get("id"))
        )

    def vpanel_label(r: dict) -> str:
        import re
        name = (r.get("vp_name") or "").strip()
        ver = (r.get("vp_version") or "").strip()
        txt = (r.get("vpanel_text") or "").strip()
        label = ""
        if name and ver:
            label = f"{name}v{ver}"
        else:
            # If the free-text vpanel already contains a version suffix, keep it
            if re.search(r"(?i)\bv\d", txt):
                label = txt
            else:
                # If we have a name without spaces and a version, join; otherwise fall back to txt
                if name and ver:
                    label = f"{name}v{ver}"
                else:
                    label = txt
        # Remove spaces to ensure a joined piece of text
        label = re.sub(r"\s+", "", label)
        return label

    ok = 0
    fail = 0
    results: list[dict] = []
    for r in rows:
        sid = choose_sid(r)
        panel = (r.get("target_bed") or "").strip()
        vpanel = vpanel_label(r)

        cmd = [
            apptainer,
            "exec",
            "-B",
            bind,
            sif,
            rscript,
            "--sampleID",
            sid,
            "--gatkgrp",
            sid,
            "--pool",
            pool,
            "--panel",
            panel,
            "--vpanel",
            vpanel,
            "--filename",
            sid,
        ]
        print("Running:", " ".join(shlex.quote(x) for x in cmd))
        if dry:
            ok += 1
            continue
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True)
            rc = proc.returncode
            if rc == 0:
                ok += 1
            else:
                fail += 1
                sys.stderr.write(f"[ERROR] {sid}: rc={rc}\n")
                if proc.stdout:
                    sys.stderr.write(proc.stdout[-1000:] + "\n")
                if proc.stderr:
                    sys.stderr.write(proc.stderr[-1000:] + "\n")
            results.append(
                {
                    "sample": sid,
                    "panel": panel,
                    "vpanel": vpanel,
                    "genelist_ok": True,
                    "returncode": rc,
                    # Keep per-sample logs small
                    "stdout": (proc.stdout or "")[-1000:]
                    if isinstance(proc.stdout, str)
                    else "",
                    "stderr": (proc.stderr or "")[-1000:]
                    if isinstance(proc.stderr, str)
                    else "",
                }
            )
        except Exception as e:
            fail += 1
            sys.stderr.write(f"[EXCEPTION] {sid}: {e}\n")
            results.append(
                {
                    "sample": sid,
                    "panel": panel,
                    "vpanel": vpanel,
                    "genelist_ok": False,
                    "returncode": 1,
                    "stdout": "",
                    "stderr": f"EXCEPTION: {e}",
                }
            )

    print(f"Summary: ok={ok} fail={fail} total={ok+fail}")

    # Write structured audit log with per-sample status so UI can render status table
    try:
        det = {
            "action": "tech_reports",
            "pool_code": pool,
            "only_external": True,
            "results": results,
            "summary": {"ok": ok, "fail": fail, "total": ok + fail},
        }
        with engine.begin() as conn:
            if pool_id is not None:
                conn.execute(
                    text(
                        "INSERT INTO mdx.audit_logs (entity_type, entity_id, action, details) "
                        "VALUES ('pool', :pid, 'format_reports', CAST(:det AS jsonb))"
                    ),
                    {"pid": pool_id, "det": _json.dumps(det)},
                )
    except Exception as e:
        # Do not fail the script if audit insert fails; just report and continue
        sys.stderr.write(f"[WARN] Failed to write audit log: {e}\n")
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
