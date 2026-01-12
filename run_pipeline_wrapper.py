#!/usr/bin/env python3
"""
MarsGenLab pipeline wrapper (Python)

Usage:
  python run_pipeline_wrapper.py POOL_ID PIPELINE_TYPE

Behavior:
- Constructs the samplesheet path: ${SAMPLESHEETS_ROOT}/${POOL_ID}.hpc.csv
- Maps PIPELINE_TYPE -> analyses_cmd set (override via ANALYSES_CMDS/ANALYSE_CMDS env or --analyses-cmds)
- Builds and runs the pipeline command:
    ${PIPELINE_CMD} --analyses_cmd "..." --samples "..." [--norun]
- Optional: submit via sbatch instead of running directly.

Environment variables (can also be supplied via flags):
- SAMPLESHEETS_ROOT   default: /data/samplesheets
- PIPELINE_CMD        default: "perl ./5.git_repos/dragen/dragen_v1.3.0/0.pipeline_managers/pipeline_manager.pl"
- ANALYSES_CMDS       override derived analyses_cmd (ANALYSE_CMDS also accepted)
- NORUN               if set, append --norun to the pipeline command (manager dry-run)
- DRY_RUN             if set, prints command and exits without executing
- SUBMIT_WITH_SBATCH  if set, uses sbatch
- SBATCH_ARGS         e.g., "-A proj -p short -t 04:00:00"
- LOG_DIR             sbatch logs dir, default: ./logs

Exit codes:
  0  success
  64 usage error
  66 missing samplesheet
  other subprocess return codes bubbled up
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import shlex
import subprocess
import sys


def derive_analyses_cmds(pipeline_type: str, env_override: str | None) -> str:
    if env_override:
        return env_override
    mapping = {
        "Somatic": "snv,cnv,sv,reporting,qc,multiqc",
        "cfDNA": "snv,reporting,qc,multiqc",
        "RNA": "sv,reporting,qc,multiqc",
        "Germline": "snv,qc,cnv,sv,reporting",
        "Mixed": "snv,cnv,sv,reporting,qc,multiqc",
    }
    return mapping.get(pipeline_type, "snv,cnv,sv,reporting,qc,multiqc")


def main() -> int:
    ap = argparse.ArgumentParser(description="Submit/Run MarsGenLab pipeline")
    ap.add_argument("pool_id", help="Pool_ID, e.g., Pool_20260043")
    ap.add_argument("pipeline_type", help="Somatic|cfDNA|RNA|Germline|Mixed")
    ap.add_argument("--samplesheets-root", default=os.getenv("SAMPLESHEETS_ROOT", "/mnt/sulley/0.samplesheets/"))
    ap.add_argument("--pipeline-cmd", default=os.getenv("PIPELINE_CMD", "perl ./5.git_repos/dragen/dragen_v1.3.0/0.pipeline_managers/pipeline_manager.pl"))
    # Accept either ANALYSES_CMDS or legacy ANALYSE_CMDS
    analyses_env = os.getenv("ANALYSES_CMDS") or os.getenv("ANALYSE_CMDS")
    ap.add_argument("--analyses-cmds", default=analyses_env)
    # Default to norun=True unless overridden (env NORUN=false or --run)
    def _is_truthy(v: str | None) -> bool:
        return str(v).lower() in ("1","true","yes","on")
    default_norun = True if os.getenv("NORUN") is None else _is_truthy(os.getenv("NORUN"))
    mex = ap.add_mutually_exclusive_group()
    mex.add_argument("--norun", dest="norun", action="store_true", default=default_norun, help="Pass --norun to pipeline manager (default)")
    mex.add_argument("--run", dest="norun", action="store_false", help="Execute without --norun")
    ap.add_argument("--dry-run", action="store_true", default=bool(os.getenv("DRY_RUN")))
    ap.add_argument("--submit-with-sbatch", action="store_true", default=bool(os.getenv("SUBMIT_WITH_SBATCH")))
    ap.add_argument("--sbatch-args", default=os.getenv("SBATCH_ARGS", ""), help="Extra sbatch args string")
    ap.add_argument("--log-dir", default=os.getenv("LOG_DIR", "./logs"))
    args = ap.parse_args()

    pool_id = args.pool_id
    pipeline_type = args.pipeline_type
    sheets_root = Path(args.samplesheets_root)
    sheet = sheets_root / f"{pool_id}.hpc.csv"
    if not sheet.exists():
        print(f"ERROR: samplesheet not found: {sheet}", file=sys.stderr)
        return 66

    analyses = derive_analyses_cmds(pipeline_type, args.analyses_cmds)
    pipeline_cmd = args.pipeline_cmd

    print(f"POOL_ID       : {pool_id}")
    print(f"PIPELINE_TYPE : {pipeline_type}")
    print(f"SAMPLESHEET   : {sheet}")
    print(f"ANALYSES_CMDS : {analyses}")
    print(f"PIPELINE_CMD  : {pipeline_cmd}")

    if args.dry_run:
        if args.submit_with_sbatch:
            print("DRY_RUN: would submit via sbatch")
        else:
            print("DRY_RUN: would run directly")
        return 0

    if args.submit_with_sbatch:
        # Prepare a job script on the fly
        log_dir = Path(args.log_dir)
        log_dir.mkdir(parents=True, exist_ok=True)
        job_name = f"MGL_{pool_id}"
        job_script = Path(os.getenv("TMPDIR", "/tmp")) / f"mgl_job_{pool_id}.sh"
        script_text = f"""#!/usr/bin/env bash
set -euo pipefail
echo "[$(date -Iseconds)] Starting pipeline for {pool_id}"
{pipeline_cmd} --analyses_cmd "{analyses}" --samples "{sheet}"{' --norun' if args.norun else ''}
"""
        job_script.write_text(script_text)
        job_script.chmod(0o755)

        sbatch_cmd = ["sbatch"]
        if args.sbatch_args:
            # Respect shell-like splitting for convenience
            sbatch_cmd.extend(shlex.split(args.sbatch_args))
        sbatch_cmd.extend([
            "-J", job_name,
            "-o", str(log_dir / f"{job_name}.%j.out"),
            "-e", str(log_dir / f"{job_name}.%j.err"),
            str(job_script),
        ])
        print("Submitting:", " ".join(shlex.quote(x) for x in sbatch_cmd))
        proc = subprocess.run(sbatch_cmd, capture_output=True, text=True)
        sys.stdout.write(proc.stdout or "")
        sys.stderr.write(proc.stderr or "")
        return proc.returncode

    # Direct execution path (blocking)
    cmd = [*shlex.split(pipeline_cmd), "--analyses_cmd", analyses, "--samples", str(sheet)]
    if args.norun:
        cmd.append("--norun")
    print("Running:", " ".join(shlex.quote(x) for x in cmd))
    proc = subprocess.run(cmd)
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
