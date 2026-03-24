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
from datetime import datetime, timezone
import re

from sqlalchemy import text

from ..config import get_settings
from ..db import SessionLocal
from ..routes.api_import import import_pool, PoolImportRequest
from .remote_runner import remote_exec, RemoteSubmitError


log = logging.getLogger(__name__)


def _job_names(jobs_stdout: str) -> list[str]:
    return [ln.strip() for ln in (jobs_stdout or "").splitlines() if ln.strip()]


def _pool_job_present(pool_code: str, job_names: list[str]) -> bool:
    if not pool_code:
        return False
    # Primary matcher: MultiQC jobs are named "multiqc<Pool_ID>".
    # Fallback matcher: standalone Pool_ID token for legacy naming.
    primary = re.compile(rf"(?<![A-Za-z0-9]){re.escape('multiqc' + pool_code)}(?![A-Za-z0-9])")
    fallback = re.compile(rf"(?<![A-Za-z0-9]){re.escape(pool_code)}(?![A-Za-z0-9])")
    return any(bool(primary.search(name) or fallback.search(name)) for name in job_names)


def _last_multiqc_submit(db, pool_id: int):
    return db.execute(
        text(
            """
            SELECT created_at, details
            FROM mdx.audit_logs
            WHERE entity_type='pool' AND action='multiqc_submit' AND entity_id=:pid
            ORDER BY created_at DESC
            LIMIT 1
            """
        ),
        {"pid": pool_id},
    ).mappings().first()


def _multiqc_submit_attempts(db, pool_id: int) -> int:
    return int(
        db.execute(
            text(
                """
                SELECT COUNT(*)
                FROM mdx.audit_logs
                WHERE entity_type='pool' AND action='multiqc_submit' AND entity_id=:pid
                """
            ),
            {"pid": pool_id},
        ).scalar()
        or 0
    )


def _utc_age_seconds(dt) -> Optional[float]:
    if dt is None:
        return None
    try:
        if getattr(dt, "tzinfo", None) is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - dt).total_seconds()
    except Exception:
        return None


def _audit_multiqc_watch(db, pool_id: int, details: dict) -> None:
    db.execute(
        text(
            "INSERT INTO mdx.audit_logs (user_id, entity_type, entity_id, action, details) "
            "VALUES (NULL, 'pool', :pid, 'multiqc_watch', CAST(:det AS jsonb))"
        ),
        {"pid": pool_id, "det": __import__("json").dumps(details)},
    )


def _last_multiqc_watch_event(db, pool_id: int, event: str):
    return db.execute(
        text(
            """
            SELECT created_at
            FROM mdx.audit_logs
            WHERE entity_type='pool'
              AND action='multiqc_watch'
              AND entity_id=:pid
              AND details->>'event'=:event
            ORDER BY created_at DESC
            LIMIT 1
            """
        ),
        {"pid": pool_id, "event": event},
    ).mappings().first()


def _audit_multiqc_watch_throttled(
    db,
    pool_id: int,
    details: dict,
    repeat_seconds: int,
) -> bool:
    """Insert multiqc_watch audit only if cooldown elapsed for same event."""
    event = str(details.get("event") or "").strip()
    if not event:
        _audit_multiqc_watch(db, pool_id, details)
        return True
    if int(repeat_seconds or 0) <= 0:
        _audit_multiqc_watch(db, pool_id, details)
        return True
    last = _last_multiqc_watch_event(db, pool_id, event)
    age_s = _utc_age_seconds(last.get("created_at") if last else None)
    if age_s is not None and age_s < int(repeat_seconds):
        return False
    _audit_multiqc_watch(db, pool_id, details)
    return True


def _audit_multiqc_submit(db, pool_id: int, pool_code: str, cmd: str, res: dict, reason: str) -> None:
    out = (res.get("stdout") or "")
    err = (res.get("stderr") or "")
    det = {
        "action": "multiqc_submit",
        "reason": reason,
        "pool_code": pool_code,
        "cmd": cmd,
        "ok": bool(res.get("ok")),
        "code": res.get("code"),
        "stdout_len": len(out),
        "stderr_len": len(err),
    }
    if not bool(res.get("ok")):
        det["stdout_tail"] = out[-512:] if out else ""
        det["stderr_tail"] = err[-512:] if err else ""
    db.execute(
        text(
            "INSERT INTO mdx.audit_logs (user_id, entity_type, entity_id, action, details) "
            "VALUES (NULL, 'pool', :pid, 'multiqc_submit', CAST(:det AS jsonb))"
        ),
        {"pid": pool_id, "det": __import__("json").dumps(det)},
    )


def _submit_multiqc(db, settings, pid: int, pool_code: str, pipeline_type: str, reason: str) -> None:
    py = settings.remote_python_cmd or "python3"
    script = settings.remote_script_path
    cmd = f"{py} {script} {pool_code} {pipeline_type or ''} multiqc"
    res = remote_exec(cmd)
    _audit_multiqc_submit(db, pid, pool_code, cmd, res, reason)
    # Best-effort marker for operator visibility (older schemas may not have the column).
    try:
        db.execute(
            text("UPDATE mdx.pools SET multiqc_submitted_at = NOW() WHERE id = :pid"),
            {"pid": pid},
        )
    except Exception:
        pass
    db.commit()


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
        jobs = _job_names(jobs_stdout)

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

            # Restart-safe state is derived from DB audit logs every iteration.
            last_submit = _last_multiqc_submit(db, pid)
            submit_attempts = _multiqc_submit_attempts(db, pid)
            max_resubmits = max(0, int(getattr(settings, "pipeline_watch_multiqc_max_resubmits", 2) or 2))
            max_total_submits = 1 + max_resubmits
            watch_s = max(60, int(getattr(settings, "pipeline_watch_multiqc_check_seconds", 300) or 300))
            exhausted_audit_repeat_s = max(
                60,
                int(getattr(settings, "pipeline_watch_exhausted_audit_repeat_seconds", 1800) or 1800),
            )
            pool_job_present = _pool_job_present(pool_code, jobs)

            # If any running job name matches the Pool_ID, keep waiting.
            if pool_job_present:
                log.debug("Pool %s: MultiQC/job present; waiting", pool_code)
                continue

            # If we've submitted before, only re-check import/resubmit every watch window.
            last_age_s = _utc_age_seconds(last_submit.get("created_at") if last_submit else None)
            if submit_attempts > 0 and last_age_s is not None and last_age_s < watch_s:
                log.debug(
                    "Pool %s: waiting watch window after submit (%ss/%ss)",
                    pool_code,
                    int(last_age_s),
                    watch_s,
                )
                continue

            # If no jobs present: if MultiQC JSON exists, import; else submit/retry MultiQC.
            try:
                reports_root = Path(get_settings().report_formatter_root.rstrip("/")) / "001.reports"
                mqc_path = reports_root / pool_code / "Stats" / "MultiQC" / f"{pool_code}.multiqc.report_data" / "multiqc_data.json"
                if mqc_path.exists():
                    try:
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
                    except Exception as e:
                        db.rollback()
                        # Import failed after job disappeared. Allow re-submit up to budget.
                        if submit_attempts < max_total_submits:
                            _audit_multiqc_watch(
                                db,
                                pid,
                                {
                                    "event": "import_failed_resubmit",
                                    "pool_code": pool_code,
                                    "submit_attempts": submit_attempts,
                                    "max_total_submits": max_total_submits,
                                    "error": str(e),
                                },
                            )
                            # Pre-submit queue refresh to avoid duplicate submission races.
                            fresh = remote_exec("squeue -h -o %j")
                            fresh_jobs = _job_names((fresh.get("stdout") or "")) if fresh.get("ok") else jobs
                            if _pool_job_present(pool_code, fresh_jobs):
                                db.commit()
                                continue
                            _submit_multiqc(db, settings, pid, pool_code, pipeline_type, "retry_after_import_failure")
                        else:
                            emitted = _audit_multiqc_watch_throttled(
                                db,
                                pid,
                                {
                                    "event": "import_failed_max_retries_reached",
                                    "pool_code": pool_code,
                                    "submit_attempts": submit_attempts,
                                    "max_total_submits": max_total_submits,
                                    "error": str(e),
                                },
                                exhausted_audit_repeat_s,
                            )
                            if emitted:
                                db.commit()
                else:
                    # No output JSON. Submit initial or retry if budget allows.
                    if submit_attempts >= max_total_submits:
                        emitted = _audit_multiqc_watch_throttled(
                            db,
                            pid,
                            {
                                "event": "missing_output_max_retries_reached",
                                "pool_code": pool_code,
                                "submit_attempts": submit_attempts,
                                "max_total_submits": max_total_submits,
                            },
                            exhausted_audit_repeat_s,
                        )
                        if emitted:
                            db.commit()
                        continue
                    # Pre-submit queue refresh to avoid duplicate submission races.
                    fresh = remote_exec("squeue -h -o %j")
                    fresh_jobs = _job_names((fresh.get("stdout") or "")) if fresh.get("ok") else jobs
                    if _pool_job_present(pool_code, fresh_jobs):
                        continue
                    reason = "initial" if submit_attempts == 0 else "retry_no_output"
                    _submit_multiqc(db, settings, pid, pool_code, pipeline_type, reason)
                    # After submission, wait for next watch windows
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
