from __future__ import annotations

"""Reprocess a MultiQC import via the HTTP API."""

import argparse

from user_scripts._api import add_common_connection_args, build_client, dump_json, print_runtime_hint



def main() -> int:
    parser = argparse.ArgumentParser(description="Reprocess MultiQC import data via POST /api/mqc/reprocess")
    parser.add_argument("--import-id", type=int, help="Specific mqc_imports.id to reprocess. Defaults to latest import.")
    add_common_connection_args(parser)
    args = parser.parse_args()

    body = {}
    if args.import_id is not None:
        body["import_id"] = args.import_id

    client, cfg = build_client(
        app_env=args.env,
        env_file=args.env_file,
        api_url=args.api_url,
        api_key=args.api_key,
        timeout_seconds=args.timeout,
    )
    print_runtime_hint(cfg)
    result = client.request("POST", "/api/mqc/reprocess", json_body=body)
    dump_json(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
