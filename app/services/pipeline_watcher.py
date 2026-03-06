from __future__ import annotations

"""
Pipeline completion watcher (MultiQC stage)

Teaching note:
- After per-sample completion (handled by sample_watcher), this watcher submits or
  detects MultiQC completion per pool using a single squeue snapshot.
- Logic:
  - For each pool in 'pipeline': if any sample still 'processing' → skip.
  - Else: all samples complete → if any job name contains the Pool_ID → still running.
    When absent, call import API to ingest MultiQC + coverage and advance to 'completed'.
"""

import asyncio
import logging
from pathlib import Path
from typing import Optional

from sqlalchemy import text

from ..config import get_settings
from ..db import SessionLocal
from ..routes.api_import import import_pool, PoolImportRequest
from .remote_runner import remote_exec, RemoteSubmitError


log = logging.getLogger(__name__)


async def start_pipeline_watcher(app) -> None:
    settings = get_settings()
    if not settings.pipeline_watch_enabled:
        log.info("Pipeline watcher disabled by config")
        return
    task = asyncio.create_task(_watch_loop())
    app.state.pipeline_watch_task = task
    log.info(
        "Pipeline watcher started (interval=%ss, host=%s)",
        settings.pipeline_watch_interval_seconds,
        settings.remote_host or "<unset>",
    )


async def stop_pipeline_watcher(app) -> None:
    task: Optional[asyncio.Task] = getattr(app.state, "pipeline_watch_task", None)
    if task:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


async def _watch_loop() -> None:
    settings = get_settings()
    interval = max(10, int(settings.pipeline_watch_interval_seconds or 60))
    while True:
        try:
            # Run blocking DB/SSH/filesystem work in a worker thread so the asyncio
            # event loop can continue serving heartbeats and requests.
            await asyncio.to_thread(_scan_once)
        except Exception as e:
            log.exception("Pipeline watcher iteration failed: %s", e)
        await asyncio.sleep(interval)


def _scan_once() -> None:
    settings = get_settings()

    # 2) For each pool in 'pipeline': if all samples complete and no pool job present,
    #    import MultiQC+coverage and advance.
    db = SessionLocal()
    lock_acquired = False
    try:
        # Leader lock: only one worker should run the watcher loop at a time.
        # Advisory locks are process-scoped and auto-release on connection close.
        got_lock = db.execute(text("SELECT pg_try_advisory_lock(982342)")).scalar()
        if not got_lock:
            return
        lock_acquired = True

        # Only the lock owner should perform remote queue polling.
        try:
            res = remote_exec('squeue -h -o %j')
        except RemoteSubmitError as e:
            log.warning("Pipeline watcher: remote unavailable: %s", e)
            return
        if not res.get("ok"):
            log.debug("Pipeline watcher: remote not enabled or not configured: %s", res)
            return
        jobs_stdout = (res.get("stdout") or "")

        rows = db.execute(text("SELECT id, pool_code, pipeline FROM mdx.pools WHERE status = 'pipeline'::mdx.pool_status")).mappings().all()
        if not rows:
            return
        # End the read-only transaction before remote IO to avoid idle-in-transaction.
        db.rollback()

        for r in rows:
            pid = int(r["id"]) ; pool_code = r["pool_code"] ; pipeline_type = (r.get("pipeline") or "")
            # Are there any processing samples left?
            processing = db.execute(
                text("SELECT 1 FROM mdx.samples WHERE pool_id=:pid AND status='processing'::mdx.sample_status LIMIT 1"),
                {"pid": pid},
            ).first()
            if processing:
                continue

            # If all samples complete, ensure MultiQC has been submitted once; then wait for it to finish
            # Check audit for prior multiqc submission
            prior = db.execute(
                text("SELECT 1 FROM mdx.audit_logs WHERE entity_type='pool' AND action='multiqc_submit' AND entity_id = :pid ORDER BY created_at DESC LIMIT 1"),
                {"pid": pid},
            ).first()
            if not prior:
                # Submit MultiQC via remote wrapper (python REMOTE_SCRIPT_PATH <Pool_ID> <Pipeline_Type> multiqc)
                try:
                    settings = get_settings()
                    py = settings.remote_python_cmd or "python3"
                    script = settings.remote_script_path
                    cmd = f"{py} {script} {pool_code} {pipeline_type or ''} multiqc"
                    res = remote_exec(cmd)
                    det = {
                        "action": "multiqc_submit",
                        "pool_code": pool_code,
                        "cmd": cmd,
                        "ok": bool(res.get("ok")),
                        "code": res.get("code"),
                        "stdout": (res.get("stdout") or "")[-2000:],
                        "stderr": (res.get("stderr") or "")[-2000:],
                    }
                    db.execute(
                        text("INSERT INTO mdx.audit_logs (user_id, entity_type, entity_id, action, details) VALUES (NULL, 'pool', :pid, 'multiqc_submit', CAST(:det AS jsonb))"),
                        {"pid": pid, "det": __import__('json').dumps(det)},
                    )
                    db.commit()
                except Exception:
                    db.rollback()
                    log.exception("Pool %s: multiqc submission failed", pool_code)
                # After submission, wait until job disappears in next iterations
                continue

            # If any running job name contains the Pool_ID, keep waiting
            if pool_code and (pool_code in jobs_stdout):
                log.debug("Pool %s: MultiQC/job present; waiting", pool_code)
                continue

            # If no jobs present: if MultiQC JSON exists, import; else submit MultiQC
            try:
                reports_root = Path(get_settings().report_formatter_root.rstrip("/")) / "001.reports"
                mqc_path = reports_root / pool_code / "Stats" / "MultiQC" / f"{pool_code}.multiqc.report_data" / "multiqc_data.json"
                if mqc_path.exists():
                    # Import MultiQC + coverage and advance status
                    req = PoolImportRequest(
                        pool_code=pool_code,
                        import_multiqc=True,
                        import_coverage=True,
                        advance_status=True,
                    )
                    import_pool(req, db=db, x_api_key=settings.api_key)
                    db.commit()
                    log.info("Pool %s: imported MultiQC/coverage and advanced to completed", pool_code)
                else:
                    # Atomically claim MultiQC submission for this pool to avoid duplicates.
                    # If the column does not exist in the DB (older schema), fall back
                    # to a best-effort submit without the claim instead of bailing out.
                    claimed = True
                    try:
                        claimed_row = db.execute(
                            text(
                                "UPDATE mdx.pools SET multiqc_submitted_at = NOW() "
                                "WHERE id = :pid AND multiqc_submitted_at IS NULL RETURNING id"
                            ),
                            {"pid": pid},
                        ).scalar()
                        claimed = bool(claimed_row)
                    except Exception:
                        # Teaching note: older DBs may not have multiqc_submitted_at; proceed anyway.
                        claimed = True
                    if not claimed:
                        # Another worker/process already claimed submission; skip
                        continue
                    # Submit MultiQC now since nothing is running and results are absent
                    py = settings.remote_python_cmd or "python3"
                    script = settings.remote_script_path
                    cmd = f"{py} {script} {pool_code} {pipeline_type or ''} multiqc"
                    res = remote_exec(cmd)
                    det = {
                        "action": "multiqc_submit",
                        "pool_code": pool_code,
                        "cmd": cmd,
                        "ok": bool(res.get("ok")),
                        "code": res.get("code"),
                        "stdout": (res.get("stdout") or "")[-2000:],
                        "stderr": (res.get("stderr") or "")[-2000:],
                    }
                    db.execute(
                        text("INSERT INTO mdx.audit_logs (user_id, entity_type, entity_id, action, details) VALUES (NULL, 'pool', :pid, 'multiqc_submit', CAST(:det AS jsonb))"),
                        {"pid": pid, "det": __import__('json').dumps(det)},
                    )
                    db.commit()
                    # After submission, wait for job to appear/disappear in next iterations
            except Exception:
                db.rollback()
                log.exception("Pool %s: submission/import step failed", pool_code)
    finally:
        if lock_acquired:
            try:
                # Clear failed transaction state before unlock attempt.
                db.rollback()
            except Exception:
                pass
            try:
                db.execute(text("SELECT pg_advisory_unlock(982342)"))
            except Exception:
                log.exception("Pipeline watcher: failed to release advisory lock")
        db.close()
