from __future__ import annotations

"""Reset a pool through the MarsGenLab HTTP API.

This is intentionally destructive at the application level:
- deletes samples for the pool,
- deletes runs for the pool,
- resets pool state back to `sequencing`.

Teaching note:
- We require an explicit confirmation unless `--yes` is passed because this is
  the CLI equivalent of a privileged operator action in the UI.
"""

import argparse

from user_scripts._api import add_common_connection_args, build_client, dump_json, print_runtime_hint


def main() -> int:
    parser = argparse.ArgumentParser(description="Force-reset a pool via POST /api/pools/{pool_code}/reset")
    parser.add_argument("pool_code", help="Pool code, e.g. Pool_3846")
    parser.add_argument("--yes", action="store_true", help="Skip the interactive confirmation prompt")
    add_common_connection_args(parser)
    args = parser.parse_args()

    if not args.yes:
        prompt = (
            f"Reset pool '{args.pool_code}'? This deletes linked samples and runs and resets the pool to sequencing. "
            "Type 'yes' to continue: "
        )
        if input(prompt).strip().lower() != "yes":
            print("Cancelled.")
            return 1

    client, cfg = build_client(
        app_env=args.env,
        env_file=args.env_file,
        api_url=args.api_url,
        api_key=args.api_key,
        timeout_seconds=args.timeout,
    )
    print_runtime_hint(cfg)
    result = client.request("POST", f"/api/pools/{args.pool_code}/reset")
    dump_json(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
