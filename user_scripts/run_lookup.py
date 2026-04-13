from __future__ import annotations

"""Resolve a run folder name to its numeric run id via the HTTP API."""

import argparse

from user_scripts._api import add_common_connection_args, build_client, dump_json, print_runtime_hint



def main() -> int:
    parser = argparse.ArgumentParser(description="Resolve a run name via GET /api/runs/{run_name}")
    parser.add_argument("run_name", help="Run folder name, e.g. 20251114_LH00575_0126_A22FYHKLT1")
    add_common_connection_args(parser)
    args = parser.parse_args()

    client, cfg = build_client(
        app_env=args.env,
        env_file=args.env_file,
        api_url=args.api_url,
        api_key=args.api_key,
        timeout_seconds=args.timeout,
    )
    print_runtime_hint(cfg)
    result = client.request("GET", f"/api/runs/{args.run_name}")
    dump_json(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
