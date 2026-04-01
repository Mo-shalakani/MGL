"""
Watch MultiQC and QC coverage roots for per-pool folders and auto-import when new data appears.

Design
- Polling loop (no extra dependencies) that checks for `multiqc_data.json` and coverage CSVs.
- Keeps a small JSON state file to remember last-seen mtimes per pool/dataset type.
- Can filter to specific pool codes via `--pool` CLI arg.

Usage
  export API_URL=http://localhost:8000
  export API_KEY=<strong-random-api-key>
  export MULTIQC_ROOT=MultiQC_data
  export QC_COVERAGE_ROOT=qc-coverage-data
  python -m scripts.watch_imports --pool Pool_3846

Notes
- Safe to run alongside the app; does not modify DB directly, only calls API endpoints.
- Poll interval (seconds) controlled by env WATCH_POLL (default 15).
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Optional

from scripts.import_multiqc import ingest as mqc_ingest, parse_json as mqc_parse_json
from scripts.import_qc_coverage import ingest as cov_ingest, parse_table as cov_parse_table


STATE_FILE = Path(".import_watch_state.json")


@dataclass
class Roots:
    mqc: Path
    cov: Path


def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text())
        except Exception:
            return {}
    return {}


def save_state(state: dict) -> None:
    try:
        STATE_FILE.write_text(json.dumps(state, indent=2, sort_keys=True))
    except Exception:
        pass


def latest_mtime_for_coverage(folder: Path) -> float:
    mt = 0.0
    for fp in folder.glob("*.csv"):
        try:
            mt = max(mt, fp.stat().st_mtime)
        except Exception:
            continue
    return mt


def import_multiqc_for_pool(api_url: str, api_key: str, folder: Path) -> Optional[dict]:
    fp = folder / "multiqc_data.json"
    if not fp.exists():
        return None
    data = mqc_parse_json(fp)
    return mqc_ingest(api_url, api_key, "multiqc_data", data=data)


def import_coverage_for_pool(api_url: str, api_key: str, folder: Path) -> Optional[dict]:
    rows: list[dict] = []
    for fp in folder.glob("*.csv"):
        rows.extend(cov_parse_table(fp))
    if not rows:
        return None
    return cov_ingest(api_url, api_key, rows)


def main() -> None:
    p = argparse.ArgumentParser(description="Watch QC roots to auto-import new data by pool")
    p.add_argument("--root-mqc", default=os.getenv("MULTIQC_ROOT", "MultiQC_data"), help="Root folder for MultiQC")
    p.add_argument("--root-cov", default=os.getenv("QC_COVERAGE_ROOT", "qc-coverage-data"), help="Root folder for coverage CSVs")
    p.add_argument("--pool", nargs="*", help="Pool codes to watch; if omitted, watch all subfolders")
    p.add_argument("--poll", type=int, default=int(os.getenv("WATCH_POLL", "15")), help="Poll interval in seconds")
    p.add_argument("--api", default=os.getenv("API_URL", "http://localhost:8000"))
    p.add_argument("--key", default=os.getenv("API_KEY"))
    args = p.parse_args()
    if not (args.key or "").strip():
        raise SystemExit("API key required. Set API_KEY or pass --key.")

    roots = Roots(mqc=Path(args.root_mqc), cov=Path(args.root_cov))
    if not roots.mqc.exists():
        print(f"[watch] MultiQC root not found: {roots.mqc}")
    if not roots.cov.exists():
        print(f"[watch] Coverage root not found: {roots.cov}")

    pools_filter = set(args.pool or [])
    state = load_state()
    running = True

    def handle_sig(sig, frame):
        nonlocal running
        running = False
        print("\n[watch] Stopping...")
    signal.signal(signal.SIGINT, handle_sig)
    signal.signal(signal.SIGTERM, handle_sig)

    print(f"[watch] Watching every {args.poll}s. Pools: {'ALL' if not pools_filter else ','.join(sorted(pools_filter))}")
    while running:
        try:
            # Enumerate pools from roots
            pools = set()
            if roots.mqc.exists():
                pools.update([p.name for p in roots.mqc.iterdir() if p.is_dir()])
            if roots.cov.exists():
                pools.update([p.name for p in roots.cov.iterdir() if p.is_dir()])
            if pools_filter:
                pools = pools & pools_filter

            for pool_code in sorted(pools):
                # MultiQC
                mqc_folder = roots.mqc / pool_code
                mqc_fp = mqc_folder / "multiqc_data.json"
                if mqc_fp.exists():
                    mt = mqc_fp.stat().st_mtime
                    last = (state.get(pool_code, {}).get("mqc_mtime") or 0)
                    if mt > last:
                        print(f"[watch][{pool_code}] Importing MultiQC ({mqc_fp})")
                        try:
                            res = import_multiqc_for_pool(args.api, args.key, mqc_folder)
                            print("  ->", res)
                            state.setdefault(pool_code, {})["mqc_mtime"] = mt
                            save_state(state)
                        except Exception as e:
                            print("  !! MultiQC import failed:", e)

                # Coverage
                cov_folder = roots.cov / pool_code
                if cov_folder.exists():
                    mt = latest_mtime_for_coverage(cov_folder)
                    last = (state.get(pool_code, {}).get("cov_mtime") or 0)
                    if mt > last and mt > 0:
                        print(f"[watch][{pool_code}] Importing coverage CSVs in {cov_folder}")
                        try:
                            res = import_coverage_for_pool(args.api, args.key, cov_folder)
                            if res:
                                print("  ->", res)
                                state.setdefault(pool_code, {})["cov_mtime"] = mt
                                save_state(state)
                            else:
                                print("  -> No rows parsed")
                        except Exception as e:
                            print("  !! Coverage import failed:", e)

            # Sleep
            for _ in range(args.poll):
                if not running:
                    break
                time.sleep(1)
        except Exception as loop_err:
            print("[watch] Loop error:", loop_err)
            time.sleep(args.poll)


if __name__ == "__main__":
    main()
