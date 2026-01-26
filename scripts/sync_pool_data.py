from __future__ import annotations

"""
Sync pool test data by copying from a real reports/runs tree into this project.

Configuration (edit these defaults or pass flags):
 - REPORTS_SRC_ROOT: absolute/relative path to the real 001.reports root (the parent of <POOL>/...)
 - RUNS_SRC_ROOT: path to the real runs root (containing <run_id>/Interop, XMLs)
 - MULTIQC_DEST_ROOT: destination MultiQC_data root in this project
 - RUNS_DEST_ROOT: destination runs root in this project
 - REPORTS_DEST_ROOT: destination 001.reports root in this project

Mappings (destination <- source):
 - runs/<run_id>/Interop/*            <-  RUNS_SRC_ROOT/<run_id>/Interop/*bin
 - runs/<run_id>/*.xml                <-  RUNS_SRC_ROOT/<run_id>/*.xml

 - MultiQC_data/<POOL>/<POOL>.multiqc.report.html  <-  001.reports/<POOL>/Stats/MultiQC/<POOL>.multiqc.report.html
 - MultiQC_data/<POOL>/*(txt|json)                  <-  001.reports/<POOL>/Stats/MultiQC/<POOL>.multiqc.report_data/*

 - 001.reports/CNVs/*                 <-  001.reports/<POOL>/CNVs/<SAMPLE>/*cnv.table
 - 001.reports/Stats/*                <-  001.reports/<POOL>/Stats/<SAMPLE>.gene-report.tsv
 - 001.reports/SVs/*                  <-  001.reports/<POOL>/SVs/<SAMPLE>.SV.vcf.filtered.report
 - 001.reports/Variants/*             <-  001.reports/<POOL>/Variants/<SAMPLE>/<SAMPLE>.vcf.vaf.report.pass

Input: samplesheet CSV with at least columns: pool_id, samp_id, run_id

Usage examples:
  python -m scripts.sync_pool_data --samplesheet ./Samplesheets/Pool_3863.csv \
      --reports-src /mnt/data/001.reports --runs-src /mnt/data/runs

This script is best-effort: it skips missing files but reports them in a summary.
"""

import argparse
import csv
import fnmatch
import os
from pathlib import Path
import shutil
from typing import Dict, List, Tuple


# ==== Configuration (edit as needed) =========================================
REPORTS_SRC_ROOT = Path(os.environ.get("REPORTS_SRC_ROOT", "/data/001.reports")).resolve()
RUNS_SRC_ROOT = Path(os.environ.get("RUNS_SRC_ROOT", "./runs")).resolve()

PROJECT_ROOT = Path(__file__).resolve().parents[1]
MULTIQC_DEST_ROOT = PROJECT_ROOT / "MultiQC_data"
RUNS_DEST_ROOT = PROJECT_ROOT / "runs"
REPORTS_DEST_ROOT = PROJECT_ROOT / "001.reports"


def read_samplesheet(path: Path) -> List[Dict[str, str]]:
    """Read CSV into list of dicts, skipping comment lines starting with '#'"""
    rows: List[Dict[str, str]] = []
    with path.open("r", encoding="utf-8", newline="") as fh:
        # Skip comment lines
        def _no_comment_lines(f):
            for line in f:
                if line.lstrip().startswith('#'):
                    continue
                yield line
        reader = csv.DictReader(_no_comment_lines(fh))
        for r in reader:
            if not r:
                continue
            # Normalize keys
            row = { (k.strip().lower() if isinstance(k, str) else k): (v.strip() if isinstance(v, str) else v) for k, v in r.items() }
            rows.append(row)
    return rows


def ensure_dir(p: Path) -> None:
    p.mkdir(parents=True, exist_ok=True)


def copy_if_exists(src: Path, dst: Path, errors: List[str], dry_run: bool = False) -> bool:
    try:
        if not src.exists():
            errors.append(f"missing: {src}")
            return False
        ensure_dir(dst.parent)
        if dry_run:
            print(f"DRYRUN copy {src} -> {dst}")
        else:
            shutil.copy2(src, dst)
        return True
    except Exception as e:
        errors.append(f"copy error: {src} -> {dst}: {e}")
        return False


def glob_copy(src_dir: Path, pattern: str, dst_dir: Path, errors: List[str], dry_run: bool = False) -> int:
    n = 0
    if not src_dir.exists():
        errors.append(f"missing dir: {src_dir}")
        return 0
    for root, _, files in os.walk(src_dir):
        for name in files:
            if fnmatch.fnmatch(name, pattern):
                src = Path(root) / name
                rel = src.relative_to(src_dir)
                dst = dst_dir / rel
                if copy_if_exists(src, dst, errors, dry_run=dry_run):
                    n += 1
    return n


def copy_nonrecursive(src_dir: Path, pattern: str, dst_dir: Path, errors: List[str], dry_run: bool = False) -> int:
    """Copy only files in src_dir matching pattern (no recursion)."""
    n = 0
    if not src_dir.exists():
        errors.append(f"missing dir: {src_dir}")
        return 0
    for entry in src_dir.iterdir():
        if entry.is_file() and fnmatch.fnmatch(entry.name, pattern):
            dst = dst_dir / entry.name
            if copy_if_exists(entry, dst, errors, dry_run=dry_run):
                n += 1
    return n


def main():
    p = argparse.ArgumentParser(description="Sync pool data for testing")
    p.add_argument("--samplesheet", required=True, help="CSV with pool_id, samp_id, run_id")
    p.add_argument("--reports-src", help="Override REPORTS_SRC_ROOT")
    p.add_argument("--runs-src", help="Override RUNS_SRC_ROOT")
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args()

    reports_src = Path(args.reports_src).resolve() if args.reports_src else REPORTS_SRC_ROOT
    runs_src = Path(args.runs_src).resolve() if args.runs_src else RUNS_SRC_ROOT
    samples = read_samplesheet(Path(args.samplesheet))

    pools = sorted({(r.get("pool_id") or r.get("pool") or r.get("proj_id") or r.get("project_id")) for r in samples if (r.get("pool_id") or r.get("pool") or r.get("proj_id") or r.get("project_id"))})
    runs = sorted({r.get("run_id") for r in samples if r.get("run_id")})
    per_pool_samples: Dict[str, List[str]] = {}
    for r in samples:
        pool = r.get("pool_id") or r.get("pool")
        samp = r.get("samp_id") or r.get("sample_id")
        if pool and samp:
            per_pool_samples.setdefault(pool, []).append(samp)

    errors: List[str] = []
    copied: List[str] = []

    # 1) runs InterOp bins and XMLs
    for run_id in runs:
        if not run_id:
            continue
        # InterOp bins (*.bin) directly under InterOp (no recursion)
        src_interop = runs_src / run_id / "InterOp"
        dst_interop = RUNS_DEST_ROOT / run_id / "InterOp"
        n = copy_nonrecursive(src_interop, "*.bin", dst_interop, errors, dry_run=args.dry_run)
        if n:
            copied.append(f"runs {run_id}: InterOp *.bin x{n}")
        # top-level XMLs for the run
        n2 = copy_nonrecursive(runs_src / run_id, "*.xml", RUNS_DEST_ROOT / run_id, errors, dry_run=args.dry_run)
        if n2:
            copied.append(f"runs {run_id}: *.xml x{n2}")

    # 2) MultiQC assets per pool
    for pool in pools:
        if not pool:
            continue
        src_mqc_root = reports_src / pool / "Stats" / "MultiQC"
        # HTML report
        src_html = src_mqc_root / f"{pool}.multiqc.report.html"
        dst_html = MULTIQC_DEST_ROOT / pool / f"{pool}.multiqc.report.html"
        if copy_if_exists(src_html, dst_html, errors, dry_run=args.dry_run):
            copied.append(f"multiqc {pool}: report html")
        # JSON/TXT from report_data
        src_data = src_mqc_root / f"{pool}.multiqc.report_data"
        dst_data = MULTIQC_DEST_ROOT / pool
        n3 = 0
        if src_data.exists():
            for root, _, files in os.walk(src_data):
                for name in files:
                    if name.endswith(".json") or name.endswith(".txt"):
                        src = Path(root) / name
                        rel = src.relative_to(src_data)
                        dst = dst_data / rel
                        if copy_if_exists(src, dst, errors, dry_run=args.dry_run):
                            n3 += 1
        if n3:
            copied.append(f"multiqc {pool}: data files x{n3}")

    # 3) Per-sample reports under 001.reports/<POOL>/...
    for pool, samp_list in per_pool_samples.items():
        for sample in sorted(set(samp_list)):
            # CNVs
            src_cnv_dir = reports_src / pool / "CNVs" / sample
            ncnv = glob_copy(src_cnv_dir, "*cnv.table", REPORTS_DEST_ROOT / pool / "CNVs" / sample, errors, dry_run=args.dry_run)
            if ncnv:
                copied.append(f"CNVs {pool}/{sample}: {ncnv}")
            # Stats (gene-report)
            src_stats = reports_src / pool / "Stats" / f"{sample}.gene-report.tsv"
            copy_if_exists(src_stats, REPORTS_DEST_ROOT / pool / "Stats" / src_stats.name, errors, dry_run=args.dry_run)
            # SVs
            src_svs = reports_src / pool / "SVs" / sample / f"{sample}.SV.vcf.filtered.report"
            copy_if_exists(src_svs, REPORTS_DEST_ROOT / pool / "SVs" / sample / src_svs.name, errors, dry_run=args.dry_run)
            # Variants (nested sample dir)
            src_var = reports_src / pool / "Variants" / sample / f"{sample}.vcf.vaf.report.pass"
            copy_if_exists(src_var, REPORTS_DEST_ROOT / pool / "Variants" / sample / src_var.name, errors, dry_run=args.dry_run)

    # Summary
    print("\n=== Sync Summary ===")
    if errors:
        print("\nErrors:")
        for e in errors:
            print("-", e)
        raise SystemExit(1)
    else:
        print("All done with no errors.")


if __name__ == "__main__":
    main()
