from __future__ import annotations

"""Trigger server-side QC import for a pool via the HTTP API."""

import argparse

from user_scripts._api import add_common_connection_args, build_client, dump_json, print_runtime_hint



def main() -> int:
    parser = argparse.ArgumentParser(description="Import pool QC data via POST /api/import/pool")
    parser.add_argument("pool_code", help="Pool code, e.g. Pool_3846")
    parser.add_argument("--no-multiqc", action="store_true", help="Skip MultiQC import")
    parser.add_argument("--no-coverage", action="store_true", help="Skip coverage import")
    parser.add_argument("--no-advance-status", action="store_true", help="Do not auto-advance status after import")
    add_common_connection_args(parser)
    args = parser.parse_args()

    body = {
        "pool_code": args.pool_code,
        "import_multiqc": not args.no_multiqc,
        "import_coverage": not args.no_coverage,
        "advance_status": not args.no_advance_status,
    }

    client, cfg = build_client(
        app_env=args.env,
        env_file=args.env_file,
        api_url=args.api_url,
        api_key=args.api_key,
        timeout_seconds=max(args.timeout, 300),
    )
    print_runtime_hint(cfg)
    result = client.request("POST", "/api/import/pool", json_body=body)
    dump_json(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
