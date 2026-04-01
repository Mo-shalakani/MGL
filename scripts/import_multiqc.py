"""
Parse MultiQC data and ingest via API.

Two modes:
- Single path mode (legacy): `--path /path/to/MultiQC_data` containing multiqc_data.json
- Pool discovery mode: scan root directory (env MULTIQC_ROOT, default ./MultiQC_data)
  and look for subfolders named by POOL CODE. Optionally restrict with `--pool`.

Usage examples:
  export API_URL=http://localhost:8000
  export API_KEY=<strong-random-api-key>
  export MULTIQC_ROOT=MultiQC_data
  # Import a single pool
  python -m scripts.import_multiqc --pool Pool_3846
  # Import all pool folders under MULTIQC_ROOT
  python -m scripts.import_multiqc
  # Legacy mode
  python -m scripts.import_multiqc --path MultiQC_data

Teaching note:
- This script keeps parsing simple: JSON -> direct data.
- It posts to a single endpoint: POST /api/mqc/ingest.
"""
from __future__ import annotations

import os
import argparse
import csv
import json
from pathlib import Path
import requests


KNOWN_FILES = {"multiqc_data.json": "multiqc_data"}


def parse_tsv(path: Path) -> list[dict]:
    with path.open("r", newline="") as fh:
        # Some files are tab-separated; some may be space-separated; default to tab
        sample = fh.read(2048)
        fh.seek(0)
        sniffer = csv.Sniffer()
        dialect = csv.excel_tab
        try:
            dialect = sniffer.sniff(sample)
        except Exception:
            pass
        reader = csv.DictReader(fh, dialect=dialect)
        return [row for row in reader]


def parse_json(path: Path) -> dict:
    return json.loads(path.read_text())


def parse_text_lines(path: Path) -> list[dict]:
    # Store as rows of {"line": "..."}
    return [{"line": line.rstrip("\n")} for line in path.read_text().splitlines()]


def ingest(api_url: str, api_key: str, file_type: str, rows: list[dict] | None = None, data: dict | None = None):
    payload = {"file_type": file_type}
    if rows is not None:
        payload["rows"] = rows
    if data is not None:
        payload["data"] = data
    r = requests.post(f"{api_url}/api/mqc/ingest", headers={"X-API-Key": api_key, "Content-Type": "application/json"}, data=json.dumps(payload))
    r.raise_for_status()
    return r.json()


def main() -> None:
    p = argparse.ArgumentParser(description="Import MultiQC data via API")
    p.add_argument("--path", help="Path to a MultiQC_data folder (legacy single import)")
    p.add_argument("--root", default=os.getenv("MULTIQC_ROOT", "MultiQC_data"), help="Root directory containing pool-code subfolders")
    p.add_argument("--pool", nargs="*", help="One or more POOL CODEs to import; if omitted, import all subfolders")
    p.add_argument("--api", default=os.getenv("API_URL", "http://localhost:8000"), help="Base API URL")
    p.add_argument("--key", default=os.getenv("API_KEY"), help="X-API-Key for ingest endpoint")
    args = p.parse_args()
    if not (args.key or "").strip():
        raise SystemExit("API key required. Set API_KEY or pass --key.")

    if args.path:
        # Legacy single-path mode
        base = Path(args.path)
        if not base.exists():
            raise SystemExit(f"Folder not found: {base}")
        for fname, ftype in KNOWN_FILES.items():
            fp = base / fname
            if not fp.exists():
                continue
            print(f"Ingesting {fp} as {ftype}...")
            data = parse_json(fp)
            res = ingest(args.api, args.key, ftype, data=data)
            print("  ->", res)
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
        fp = folder / "multiqc_data.json"
        if not fp.exists():
            print(f"Skipping {pool_code}: multiqc_data.json not found")
            continue
        print(f"[{pool_code}] Ingesting {fp} ...")
        data = parse_json(fp)
        res = ingest(args.api, args.key, "multiqc_data", data=data)
        print("  ->", res)


if __name__ == "__main__":
    main()
