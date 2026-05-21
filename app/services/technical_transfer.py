from __future__ import annotations

"""Technical sample transfer planning and submission helpers.

Teaching note:
- Keep origin derivation and remote command construction in one service so the
  UI route does not need to duplicate pool/sample classification rules.
- The remote wrapper already knows how to create per-job artifacts; our job is
  to provide a stable per-pool work directory and a validated sample split.
"""

from dataclasses import dataclass
import json
from pathlib import PurePosixPath
import shlex

from sqlalchemy import text
from sqlalchemy.orm import Session

from ..config import get_settings


class TechnicalTransferError(Exception):
    """Raised when a pool's technical transfer plan cannot be built safely."""


@dataclass(frozen=True)
class TechnicalTransferPlan:
    origin: str
    sample_ids: list[str]
    work_dir: str
    downstream_command: str
    command: str


@dataclass(frozen=True)
class TechnicalTransferResult:
    origin: str
    sample_ids: list[str]
    work_dir: str
    command: str
    remote_result: dict


def _origin_from_vpanel(vpanel: str | None) -> str | None:
    raw = (vpanel or "").strip().upper()
    if "BARTS" in raw:
        return "BARTS"
    if "GOSH" in raw:
        return "GOSH"
    return None


def _pool_work_dir(root_dir: str, pool_code: str) -> str:
    root = (root_dir or "").strip()
    if not root:
        raise TechnicalTransferError("Transfer work directory root is not configured")
    return str(PurePosixPath(root) / str(pool_code).strip())


def build_pool_transfer_plans(db: Session, pool_id: int, pool_code: str) -> list[TechnicalTransferPlan]:
    """Split a pool's technical samples into GOSH/BARTS transfer commands."""
    settings = get_settings()
    rows = db.execute(
        text(
            """
            SELECT s.id,
                   COALESCE(s.molecular_sample_id, '') AS molecular_sample_id,
                   COALESCE(s.ngs_sample_name, '') AS ngs_sample_name,
                   COALESCE(s.vpanel, '') AS vpanel
            FROM mdx.samples s
            WHERE s.pool_id = :pid
              AND s.external = TRUE
            ORDER BY s.id
            """
        ),
        {"pid": pool_id},
    ).mappings().all()

    if not rows:
        return []

    grouped: dict[str, list[str]] = {"GOSH": [], "BARTS": []}
    problems: list[str] = []
    for row in rows:
        sample_id = str(row.get("molecular_sample_id") or "").strip()
        ngs_sample_name = str(row.get("ngs_sample_name") or "").strip()
        vpanel = str(row.get("vpanel") or "").strip()
        display_id = sample_id or ngs_sample_name or str(row.get("id") or "")
        if not sample_id:
            problems.append(f"{display_id}: missing molecular_sample_id")
            continue
        origin = _origin_from_vpanel(vpanel)
        if origin is None:
            problems.append(f"{display_id}: unmatched vpanel '{vpanel}'")
            continue
        grouped[origin].append(sample_id)

    if problems:
        raise TechnicalTransferError(
            "Technical transfer aborted because some technical samples could not be classified: "
            + "; ".join(problems[:10])
        )

    plans: list[TechnicalTransferPlan] = []
    origin_roots = {
        "GOSH": settings.tech_transfer_gosh_remote_dir,
        "BARTS": settings.tech_transfer_barts_remote_dir,
    }
    origin_commands = {
        "GOSH": settings.tech_transfer_gosh_command,
        "BARTS": settings.tech_transfer_barts_command,
    }
    for origin in ("GOSH", "BARTS"):
        sample_ids = grouped[origin]
        if not sample_ids:
            continue
        work_dir = _pool_work_dir(origin_roots[origin], pool_code)
        downstream_command = (origin_commands[origin] or "").strip()
        if not downstream_command:
            raise TechnicalTransferError(f"Transfer command is not configured for origin {origin}")
        command = " ".join(
            [
                shlex.quote(settings.tech_transfer_python_cmd or "python3"),
                shlex.quote(settings.tech_transfer_script_path),
                "--pool",
                shlex.quote(pool_code),
                "--origin",
                shlex.quote(origin),
                "--work-dir",
                shlex.quote(work_dir),
                "--samples-json",
                shlex.quote(json.dumps(sample_ids)),
                "--command",
                shlex.quote(downstream_command),
            ]
        )
        plans.append(
            TechnicalTransferPlan(
                origin=origin,
                sample_ids=sample_ids,
                work_dir=work_dir,
                downstream_command=downstream_command,
                command=command,
            )
        )
    return plans


def submit_pool_transfers(
    db: Session,
    *,
    pool_id: int,
    pool_code: str,
    dry_run: bool = False,
) -> list[TechnicalTransferResult]:
    """Submit one transfer wrapper call per technical-sample origin."""
    settings = get_settings()
    if not settings.tech_transfer_enabled:
        return []
    if not settings.tech_transfer_host or not settings.tech_transfer_user or not settings.tech_transfer_script_path:
        raise TechnicalTransferError("Technical transfer SSH settings are incomplete")

    plans = build_pool_transfer_plans(db, pool_id, pool_code)
    results: list[TechnicalTransferResult] = []
    for plan in plans:
        cmd = plan.command + (" --dry-run" if dry_run else "")
        try:
            # Import at call time so unit tests that only exercise planning logic
            # do not require the optional Paramiko dependency.
            from .remote_runner import RemoteSubmitError, remote_exec_on

            remote_result = remote_exec_on(
                settings.tech_transfer_host,
                settings.tech_transfer_port,
                settings.tech_transfer_user,
                settings.tech_transfer_password,
                cmd,
            )
        except RemoteSubmitError as exc:
            remote_result = {"ok": False, "reason": "ssh_error", "stderr": str(exc)}
        results.append(
            TechnicalTransferResult(
                origin=plan.origin,
                sample_ids=plan.sample_ids,
                work_dir=plan.work_dir,
                command=cmd,
                remote_result=remote_result,
            )
        )
    return results
