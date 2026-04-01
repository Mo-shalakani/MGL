from __future__ import annotations

"""
CLI to manage assay panels (mdx.panels) via the app API.

Usage examples (inside container):
- List:  python -m scripts.panels_cli list
- Add:   python -m scripts.panels_cli add --ngs-panel SOLID_CORE --bed targets/solid_core_v1.bed --version 1.0
- Add (auto-version): python -m scripts.panels_cli add --ngs-panel SOLID_CORE --bed targets/solid_core_v2.bed

Teaching note:
- Uses API key auth and validates BED path existence server-side.
"""

import argparse
import os
import sys
import requests


def api_url() -> str:
    return os.getenv("API_URL", "http://127.0.0.1:8000")


def api_key() -> str:
    key = (os.getenv("API_KEY") or "").strip()
    if not key:
        raise SystemExit("API key required. Set API_KEY in your environment.")
    return key


def cmd_list(args):
    r = requests.get(f"{api_url()}/api/panels", headers={"X-API-Key": api_key()})
    r.raise_for_status()
    rows = r.json()
    for p in rows:
        print(f"{p['id']:>4}  {p['ngs_panel']:<20}  v{p.get('version','1.0'):<4}  {p.get('ngs_bed_file','')}")


def cmd_add(args):
    body = {
        "ngs_panel": args.ngs_panel,
        "ngs_bed_file": args.bed,
    }
    if args.version:
        body["version"] = args.version
    if args.full_name:
        body["ngs_panel_full_name"] = args.full_name
    r = requests.post(f"{api_url()}/api/panels", json=body, headers={"X-API-Key": api_key()})
    if r.status_code >= 400:
        print("Error:", r.status_code, r.text, file=sys.stderr)
        r.raise_for_status()
    p = r.json()
    print("Created panel:", p)


def main():
    p = argparse.ArgumentParser(description="Manage mdx.panels via API")
    sub = p.add_subparsers(dest="cmd", required=True)
    p_list = sub.add_parser("list", help="List panels")
    p_list.set_defaults(func=cmd_list)

    p_add = sub.add_parser("add", help="Add a panel (auto-increments version if omitted)")
    p_add.add_argument("--ngs-panel", required=True)
    p_add.add_argument("--bed", required=True, help="BED path; absolute or relative to RESOURCES_LOCATION")
    p_add.add_argument("--version", help="Version (e.g., 1.0); auto if omitted")
    p_add.add_argument("--full-name", help="Human-friendly full name")
    p_add.set_defaults(func=cmd_add)

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
