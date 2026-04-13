from __future__ import annotations

"""List runs through the MarsGenLab HTTP API."""

import argparse

from user_scripts._api import add_common_connection_args, build_client, dump_json, print_runtime_hint



def main() -> int:
    parser = argparse.ArgumentParser(description="List runs via GET /api/runs")
    parser.add_argument("--q", help="Substring filter for run_name")
    parser.add_argument("--pool-code", help="Restrict results to a pool code")
    parser.add_argument("--limit", type=int, default=50, help="Maximum rows to return (default: 50)")
    parser.add_argument("--offset", type=int, default=0, help="Pagination offset (default: 0)")
    add_common_connection_args(parser)
    args = parser.parse_args()

    params = {
        "limit": args.limit,
        "offset": args.offset,
    }
    if args.q:
        params["q"] = args.q
    if args.pool_code:
        params["pool_code"] = args.pool_code

    client, cfg = build_client(
        app_env=args.env,
        env_file=args.env_file,
        api_url=args.api_url,
        api_key=args.api_key,
        timeout_seconds=args.timeout,
    )
    print_runtime_hint(cfg)
    result = client.request("GET", "/api/runs", params=params)
    dump_json(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
