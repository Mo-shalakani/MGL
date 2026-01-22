#!/usr/bin/env python3
"""
MarsGenLab pipeline wrapper (minimal)

Usage:
  python run_pipeline_wrapper.py POOL_ID PIPELINE_TYPE [multiqc]

Behavior:
- Builds samplesheet path: ${SAMPLESHEETS_ROOT}/${POOL_ID}.hpc.csv (default /data/samplesheets)
- Maps PIPELINE_TYPE → analyses_cmd internally
- Runs: perl ./5.git_repos/dragen/dragen_v1.3.0/0.pipeline_managers/pipeline_manager.pl \
        --analyses_cmd "<analyses>" --samples "<sheet>"
"""

import argparse
import os
import shlex
import subprocess
import sys
from pathlib import Path


def analyses_for(pipeline_type):
    mapping = {
        "Somatic": "snv,qc,cnv,sv,reporting",
        "cfDNA": "snv,reporting,qc",
        "RNA": "sv,reporting,qc",
        "Germline": "snv,qc,cnv,sv,reporting",
        "Mixed": "snv,cnv,sv,reporting,qc",
    }
    return mapping.get(pipeline_type, "PIPELINE TYPE MISSING")


def main():
    p = argparse.ArgumentParser(description="Run pipeline manager for a pool")
    p.add_argument("pool_id")
    p.add_argument("pipeline_type")
    p.add_argument("mode", nargs="?", default="pipeline", help="pipeline|multiqc (multiqc runs only the MultiQC stage)")
    args = p.parse_args()

    pool_id = args.pool_id
    pipeline_type = args.pipeline_type
    mode = (args.mode or "pipeline").strip().lower()

    sheets_root = '/mnt/sulley/0.samplesheets'
    sheet = Path(sheets_root) / f"{pool_id}.hpc.csv"
    if not sheet.exists():
        print(f"ERROR: samplesheet not found: {sheet}", file=sys.stderr)
        return 66

    # Determine analyses and manager path
    if mode == "multiqc":
        analyses = "multiqc"
    else:
        analyses = analyses_for(pipeline_type)
    # Choose pipeline manager path based on pipeline type (Somatic uses different manager root)
    if (pipeline_type or "").strip().lower() == "somatic":
        pipeline_cmd = "perl /mnt/software/9.scripts/0.pipeline_managers/pipeline_manager.pl"
    else:
        pipeline_cmd = "perl /mnt/data/5.git_repos/dragen/dragen_v1.3.1/0.pipeline_managers/pipeline_manager.pl"

    cmd = [*shlex.split(pipeline_cmd), "--analyses_cmd", analyses, "--samples", str(sheet)]

    print(f"POOL_ID       : {pool_id}")
    print(f"PIPELINE_TYPE : {pipeline_type}")
    print(f"SAMPLESHEET   : {sheet}")
    print(f"ANALYSES_CMDS : {analyses}")
    print(f"MODE          : {mode}")
    print("Running:", " ".join(shlex.quote(c) for c in cmd))

    proc = subprocess.run(cmd)
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
