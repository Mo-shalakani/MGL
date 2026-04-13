from __future__ import annotations

"""Update pool status through the MarsGenLab HTTP API."""

import argparse

from user_scripts._api import add_common_connection_args, build_client, dump_json, print_runtime_hint


VALID_STATUSES = ["sequencing", "pipeline", "completed", "failed"]


def main() -> int:
    parser = argparse.ArgumentParser(description="Update pool status via PATCH /api/pools/{pool_code}/status")
    parser.add_argument("pool_code", help="Pool code, e.g. Pool_3846")
    parser.add_argument("status", choices=VALID_STATUSES, help="Target pool status")
    parser.add_argument("--reason", help="Optional audit reason")
    parser.add_argument("--force", action="store_true", help="Force an otherwise invalid transition")
    add_common_connection_args(parser)
    args = parser.parse_args()

    body = {
        "status": args.status,
        "force": bool(args.force),
    }
    if args.reason:
        body["reason"] = args.reason

    client, cfg = build_client(
        app_env=args.env,
        env_file=args.env_file,
        api_url=args.api_url,
        api_key=args.api_key,
        timeout_seconds=args.timeout,
    )
    print_runtime_hint(cfg)
    result = client.request("PATCH", f"/api/pools/{args.pool_code}/status", json_body=body)
    dump_json(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
