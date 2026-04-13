from __future__ import annotations

"""Unified operator CLI for MarsGenLab HTTP API tasks.

Teaching note:
- A single entrypoint improves discoverability for infrequent operators.
- Subcommands preserve explicitness while keeping related actions under one tool.
- We still keep the smaller scripts because they are useful for shell history,
  automation, and narrow task-focused invocation.
"""

import argparse

from user_scripts._api import add_common_connection_args, build_client, dump_json, print_runtime_hint


VALID_STATUSES = ["sequencing", "pipeline", "completed", "failed"]


class DescriptiveArgumentParser(argparse.ArgumentParser):
    """ArgumentParser that appends a short usage guide to top-level help."""

    def format_help(self) -> str:
        text = super().format_help()
        if self.prog.endswith("mgl.py") or self.prog.endswith("user_scripts.mgl"):
            text += (
                "\nCommon uses:\n"
                "  reset a pool to a clean sequencing state\n"
                "    python -m user_scripts.mgl pool-reset Pool_3846 --env local --yes\n"
                "\n"
                "  move a pool to pipeline\n"
                "    python -m user_scripts.mgl pool-status Pool_3846 pipeline --env local --reason \"manual submit\"\n"
                "\n"
                "  list runs for a pool\n"
                "    python -m user_scripts.mgl runs-list --env test --pool-code Pool_3846 --limit 20\n"
                "\n"
                "  look up a run id from a run folder name\n"
                "    python -m user_scripts.mgl run-lookup 20251114_LH00575_0126_A22FYHKLT1 --env local\n"
                "\n"
                "  trigger server-side QC import for a pool\n"
                "    python -m user_scripts.mgl pool-import Pool_3846 --env prod\n"
                "\n"
                "  rebuild MultiQC mappings and derived metrics\n"
                "    python -m user_scripts.mgl mqc-reprocess --env local --import-id 1234\n"
            )
        return text


def _add_connection_group(parser: argparse.ArgumentParser) -> None:
    add_common_connection_args(parser)


def cmd_pool_reset(args) -> int:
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


def cmd_pool_status(args) -> int:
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


def cmd_runs_list(args) -> int:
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


def cmd_run_lookup(args) -> int:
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


def cmd_pool_import(args) -> int:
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


def cmd_mqc_reprocess(args) -> int:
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


def build_parser() -> argparse.ArgumentParser:
    parser = DescriptiveArgumentParser(
        description=(
            "MarsGenLab operator CLI for a small set of API-backed maintenance tasks. "
            "Choose the same env profile as the running app so the API key matches."
        )
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_reset = sub.add_parser(
        "pool-reset",
        help="Reset a pool back to sequencing and remove linked samples/runs",
        description="Call POST /api/pools/{pool_code}/reset.",
    )
    p_reset.add_argument("pool_code", help="Pool code, e.g. Pool_3846")
    p_reset.add_argument("--yes", action="store_true", help="Skip the interactive confirmation prompt")
    _add_connection_group(p_reset)
    p_reset.set_defaults(func=cmd_pool_reset)

    p_status = sub.add_parser(
        "pool-status",
        help="Update pool status with optional force and audit reason",
        description="Call PATCH /api/pools/{pool_code}/status.",
    )
    p_status.add_argument("pool_code", help="Pool code, e.g. Pool_3846")
    p_status.add_argument("status", choices=VALID_STATUSES, help="Target pool status")
    p_status.add_argument("--reason", help="Optional audit reason")
    p_status.add_argument("--force", action="store_true", help="Force an otherwise invalid transition")
    _add_connection_group(p_status)
    p_status.set_defaults(func=cmd_pool_status)

    p_runs = sub.add_parser(
        "runs-list",
        help="List runs with optional search and pool filters",
        description="Call GET /api/runs.",
    )
    p_runs.add_argument("--q", help="Substring filter for run_name")
    p_runs.add_argument("--pool-code", help="Restrict results to a pool code")
    p_runs.add_argument("--limit", type=int, default=50, help="Maximum rows to return (default: 50)")
    p_runs.add_argument("--offset", type=int, default=0, help="Pagination offset (default: 0)")
    _add_connection_group(p_runs)
    p_runs.set_defaults(func=cmd_runs_list)

    p_lookup = sub.add_parser(
        "run-lookup",
        help="Resolve a run folder name to its numeric run id",
        description="Call GET /api/runs/{run_name}.",
    )
    p_lookup.add_argument("run_name", help="Run folder name, e.g. 20251114_LH00575_0126_A22FYHKLT1")
    _add_connection_group(p_lookup)
    p_lookup.set_defaults(func=cmd_run_lookup)

    p_import = sub.add_parser(
        "pool-import",
        help="Trigger server-side MultiQC and coverage import for a pool",
        description="Call POST /api/import/pool.",
    )
    p_import.add_argument("pool_code", help="Pool code, e.g. Pool_3846")
    p_import.add_argument("--no-multiqc", action="store_true", help="Skip MultiQC import")
    p_import.add_argument("--no-coverage", action="store_true", help="Skip coverage import")
    p_import.add_argument("--no-advance-status", action="store_true", help="Do not auto-advance status after import")
    _add_connection_group(p_import)
    p_import.set_defaults(func=cmd_pool_import)

    p_reprocess = sub.add_parser(
        "mqc-reprocess",
        help="Rebuild MultiQC mappings and derived metrics for an import",
        description="Call POST /api/mqc/reprocess.",
    )
    p_reprocess.add_argument("--import-id", type=int, help="Specific mqc_imports.id to reprocess. Defaults to latest import.")
    _add_connection_group(p_reprocess)
    p_reprocess.set_defaults(func=cmd_mqc_reprocess)

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
