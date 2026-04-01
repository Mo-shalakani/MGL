"""
Import QC coverage metrics from a folder into the app via API.

Expected input
- CSV/TSV files with per-sample rows. The script looks for the following columns:
  - sample_name (or Sample / sample)
  - one of:
    - "Aligned bases in QC coverage region pct" OR "Aligned bases in QC coverage region (%)" OR aligned_bases_pct
  - "Average alignment coverage over QC coverage region" OR avg_alignment_cov
  - one of:
    - "Aligned reads in QC coverage region pct" OR "Aligned reads in QC coverage region (%)" OR aligned_reads_pct

Usage:
  export API_URL=http://localhost:8000
  export API_KEY=<strong-random-api-key>
  export QC_COVERAGE_ROOT=qc-coverage-data
  # Import a single pool
  python -m scripts.import_qc_coverage --pool Pool_3846
  # Import all pool folders under QC_COVERAGE_ROOT
  python -m scripts.import_qc_coverage
"""
from __future__ import annotations

import argparse
import csv
import json
import os
from pathlib import Path
import requests


POSSIBLE_HEADERS = {
    "sample": ["sample_name", "Sample", "sample"],
    "aligned_bases_pct": [
        "Aligned bases in QC coverage region pct",
        "Aligned bases in QC coverage region (%)",
        "aligned_bases_pct",
    ],
    "avg_alignment_cov": [
        "Average alignment coverage over QC coverage region",
        "avg_alignment_cov",
    ],
    "aligned_reads_pct": [
        "Aligned reads in QC coverage region pct",
        "Aligned reads in QC coverage region (%)",
        "aligned_reads_pct",
    ],
}


def parse_table(path: Path) -> list[dict]:
    """Parse coverage CSV with rows like:
    COVERAGE SUMMARY,,Aligned bases in QC coverage region,4162614755,73.42

    We derive sample_name from the filename (prefix before first dot).
    """
    sample_name = path.name.split(".")[0]
    rows: list[dict] = []
    aligned_bases_pct = None
    avg_alignment_cov = None
    aligned_reads_pct = None
    with path.open("r", newline="") as fh:
        reader = csv.reader(fh)
        for row in reader:
            if not row or len(row) < 3:
                continue
            if (row[0] or "").strip() != "COVERAGE SUMMARY":
                continue
            metric = (row[2] or "").strip()
            val = (row[3] if len(row) > 3 else None)
            pct = (row[4] if len(row) > 4 else None)
            if metric == "Aligned bases in QC coverage region":
                aligned_bases_pct = pct
            elif metric == "Average alignment coverage over QC coverage region":
                avg_alignment_cov = val
            elif metric == "Aligned reads in QC coverage region":
                aligned_reads_pct = pct
    # Only append if at least one metric was found
    if aligned_bases_pct is not None or avg_alignment_cov is not None or aligned_reads_pct is not None:
        rows.append({
            "sample_name": sample_name,
            "aligned_bases_pct": aligned_bases_pct,
            "avg_alignment_cov": avg_alignment_cov,
            "aligned_reads_pct": aligned_reads_pct,
        })
    return rows


def ingest(api_url: str, api_key: str, rows: list[dict]) -> dict:
    payload = {"file_type": "qc_coverage", "rows": rows}
    r = requests.post(f"{api_url}/api/mqc/ingest", headers={"X-API-Key": api_key, "Content-Type": "application/json"}, data=json.dumps(payload))
    r.raise_for_status()
    return r.json()


def main() -> None:
    p = argparse.ArgumentParser(description="Import QC coverage metrics via API")
    p.add_argument("--path", help="Path to a single pool folder (legacy)")
    p.add_argument("--root", default=os.getenv("QC_COVERAGE_ROOT", "qc-coverage-data"), help="Root directory containing pool-code subfolders")
    p.add_argument("--pool", nargs="*", help="One or more POOL CODEs to import; if omitted, import all subfolders")
    p.add_argument("--api", default=os.getenv("API_URL", "http://localhost:8000"), help="Base API URL")
    p.add_argument("--key", default=os.getenv("API_KEY"), help="X-API-Key for ingest endpoint")
    args = p.parse_args()
    if not (args.key or "").strip():
        raise SystemExit("API key required. Set API_KEY or pass --key.")

    if args.path:
        base = Path(args.path)
        if not base.exists():
            raise SystemExit(f"Folder not found: {base}")
        all_rows: list[dict] = []
        files = list(base.glob("*.csv"))
        for fp in files:
            print("Parsing:", fp.name)
            rows = parse_table(fp)
            print("  rows:", len(rows))
            all_rows.extend(rows)
        if not all_rows:
            raise SystemExit("No rows found; ensure CSV files with expected content")
        res = ingest(args.api, args.key, all_rows)
        print("Ingest result:", res)
        return

    root = Path(args.root)
    if not root.exists():
        raise SystemExit(f"Root not found: {root}")

    # Determine pools to import
    pools: list[str]
    if args.pool:
        pools = args.pool
    else:
        pools = [p.name for p in root.iterdir() if p.is_dir()]
    if not pools:
        print("No pool folders found under", root)
        return

    for pool_code in pools:
        folder = root / pool_code
        if not folder.is_dir():
            print(f"Skipping {pool_code}: not a directory under {root}")
            continue
        files = list(folder.glob("*.csv"))
        if not files:
            print(f"Skipping {pool_code}: no CSV files found")
            continue
        all_rows: list[dict] = []
        for fp in files:
            rows = parse_table(fp)
            all_rows.extend(rows)
        if not all_rows:
            print(f"[{pool_code}] No rows parsed; check input format")
            continue
        print(f"[{pool_code}] Ingesting {len(all_rows)} row(s)")
        res = ingest(args.api, args.key, all_rows)
        print("  ->", res)


if __name__ == "__main__":
    main()
