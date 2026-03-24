from __future__ import annotations

"""
Run completion watcher

Teaching note:
- A lightweight background task polls for Illumina run completion by checking
  for both "CopyComplete.txt" and "RTAComplete.txt" sentinels in each run folder.
- When a run completes and the associated pool is in 'sequencing', we import
  InterOp metrics using the same code path as the API and advance status to
  'pipeline'.
- Polling is simple and robust; if you later need stronger guarantees or scale,
  consider a job queue (RQ/Celery) or filesystem inotify where available.
"""

import asyncio
import logging
from pathlib import Path
from typing import Any, Optional

from sqlalchemy import text

from ..config import get_settings
from ..db import SessionLocal
from ..routes.api_import import (
    import_interop,
    import_interop_lanes,
    InteropImportRequest,
    InteropLaneOverallRequest,
)


log = logging.getLogger(__name__)


def _compact_status_update_payload(payload: Any) -> Any:
    if not isinstance(payload, dict):
        return payload
    out: dict[str, Any] = {}
    for k in ("ok", "pool_code", "status", "error", "error_type", "error_detail"):
        if payload.get(k) is not None:
            out[k] = payload.get(k)
    rs = payload.get("remote_submission")
    if isinstance(rs, dict):
        rs_out: dict[str, Any] = {}
        for k in (
            "ok",
            "job_id",
            "skipped",
            "reason",
            "error",
            "code",
            "stdout_len",
            "stderr_len",
            "stdout_artifact_path",
            "stderr_artifact_path",
            "artifact_error",
        ):
            if rs.get(k) is not None:
                rs_out[k] = rs.get(k)
        out["remote_submission"] = rs_out
    return out


def _compact_interop_result(payload: Any) -> Any:
    if not isinstance(payload, dict):
        return payload
    out: dict[str, Any] = {}
    for k in ("ok", "run_folder", "lanes_detected", "summary_rows", "lane_rows", "lanes_upserted"):
        if payload.get(k) is not None:
            out[k] = payload.get(k)
    if "status_update" in payload:
        out["status_update"] = _compact_status_update_payload(payload.get("status_update"))
    return out


async def start_runs_watcher(app) -> None:
    """Spawn the background watcher task and attach it to app.state.

    Teaching note:
    - We keep a handle to the task so it can be cancelled cleanly on shutdown.
    """
    settings = get_settings()
    if not settings.runs_watch_enabled:
        log.info("Runs watcher disabled by config")
        return
    task = asyncio.create_task(_watch_loop())
    app.state.runs_watch_task = task
    log.info("Runs watcher started (interval=%ss, root=%s)", settings.runs_watch_interval_seconds, settings.runs_watch_root)


async def stop_runs_watcher(app) -> None:
    task: Optional[asyncio.Task] = getattr(app.state, "runs_watch_task", None)
    if task:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


async def _watch_loop() -> None:
    settings = get_settings()
    interval = max(10, int(settings.runs_watch_interval_seconds or 300))
    root = Path(settings.runs_watch_root)
    # Teaching note: use a simple while True + sleep loop. Keep iterations short.
    while True:
        try:
            # Run blocking DB/FS/interop work off the event loop so Uvicorn heartbeats
            # are not starved under Gunicorn worker supervision.
            await asyncio.to_thread(_scan_once, root)
        except Exception as e:
            log.exception("Runs watcher iteration failed: %s", e)
        await asyncio.sleep(interval)


def _scan_once(root: Path) -> None:
    """One polling iteration: find pools in 'sequencing' and detect completion.

    Logic:
    - Select pools with status 'sequencing' and a non-null run_folder_id.
    - For each pool, check `<root>/<run_folder_id>/CopyComplete.txt` and
      `<root>/<run_folder_id>/RTAComplete.txt`.
    - If both are present, invoke InterOp import for that run and advance pool status.

    Idempotency:
    - The import endpoint upserts interop rows and only advances status when appropriate,
      so re-running is safe. We also skip if no run folder is configured.
    """
    settings = get_settings()
    # Use a short-lived session for this scan
    db = SessionLocal()
    lock_acquired = False
    try:
        # Leader lock: only one worker should run the watcher loop at a time.
        # Advisory locks are process-scoped and auto-release on connection close.
        got_lock = db.execute(text("SELECT pg_try_advisory_lock(982341)")).scalar()
        if not got_lock:
            return
        lock_acquired = True

        rows = db.execute(
            text(
                """
                SELECT id, pool_code, COALESCE(run_folder_id, '') AS run_folder_id
                FROM mdx.pools
                WHERE status = 'sequencing'::mdx.pool_status
                """
            )
        ).mappings().all()
        # End the read-only transaction before filesystem work to avoid idle-in-transaction.
        db.rollback()

        for r in rows:
            pool_code = r["pool_code"]
            run_folder = (r["run_folder_id"] or "").strip()
            if not run_folder:
                # No run folder associated yet; skip
                continue
            run_path = root / run_folder
            rta_marker = run_path / "RTAComplete.txt"
            copy_marker = run_path / "CopyComplete.txt"
            if not (rta_marker.exists() and copy_marker.exists()):
                log.debug(
                    "[watch] Waiting for completion markers for run %s (pool %s): RTA=%s Copy=%s",
                    run_folder,
                    pool_code,
                    str(rta_marker.exists()),
                    str(copy_marker.exists()),
                )
                continue

            log.info("Detected CopyComplete.txt + RTAComplete.txt for run %s (pool %s)", run_folder, pool_code)
            # Import InterOp lanes + summary and advance status to 'pipeline' using existing route logic
            try:
                # 1) Per-lane aggregates
                lanes_res = import_interop_lanes(
                    InteropLaneOverallRequest(run_folder=run_folder, pool_code=pool_code, advance_status=False),
                    db=db,
                    x_api_key=settings.api_key,
                )
                # 2) Summary (also advances status to pipeline)
                summary_res = import_interop(
                    InteropImportRequest(run_folder=run_folder, pool_code=pool_code, advance_status=True),
                    db=db,
                    x_api_key=settings.api_key,
                )
                # Audit the combined auto-import as a single action on the pool
                det = {
                    "by": "watcher",
                    "run_folder": run_folder,
                    "interop_lanes": _compact_interop_result(lanes_res),
                    "interop_summary": _compact_interop_result(summary_res),
                }
                pid_row = db.execute(
                    text("SELECT id FROM mdx.pools WHERE pool_code=:c"),
                    {"c": pool_code},
                ).mappings().first()
                if pid_row:
                    db.execute(
                        text(
                            "INSERT INTO mdx.audit_logs (user_id, entity_type, entity_id, action, details) "
                            "VALUES (NULL, 'pool', :pid, 'interop_auto_import', CAST(:det AS jsonb))"
                        ),
                        {"pid": int(pid_row["id"]), "det": __import__('json').dumps(det)},
                    )
                db.commit()
                log.info("InterOp lanes+summary imported for run %s; pool %s advanced to pipeline", run_folder, pool_code)
            except Exception:
                db.rollback()
                log.exception("Interop import failed for run %s (pool %s)", run_folder, pool_code)
    finally:
        if lock_acquired:
            try:
                # Clear failed transaction state before unlock attempt.
                db.rollback()
            except Exception:
                pass
            try:
                db.execute(text("SELECT pg_advisory_unlock(982341)"))
            except Exception:
                log.exception("Runs watcher: failed to release advisory lock")
        db.close()
