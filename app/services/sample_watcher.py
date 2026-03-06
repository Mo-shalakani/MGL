from __future__ import annotations

"""
Sample completion watcher

- Periodically SSH to the Slurm head and fetch current job names (one call).
- For pools in 'pipeline', mark samples with status='processing' as complete
  when their Sample_ID is not present in the squeue job-name list.
- Records completion timestamp and audits transitions.

Assumptions (current phase):
- Absence in queue == complete (we'll harden later with sacct state).
- We grep for the Sample_ID only (job names are not yet standardized).
"""

import asyncio
import logging
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import text

from ..config import get_settings
from ..db import SessionLocal
from .remote_runner import remote_exec, RemoteSubmitError


log = logging.getLogger(__name__)


async def start_sample_watcher(app) -> None:
    settings = get_settings()
    enabled = getattr(settings, "samples_watch_enabled", True)
    if not enabled:
        log.info("Sample watcher disabled by config")
        return
    task = asyncio.create_task(_watch_loop())
    app.state.sample_watch_task = task
    log.info(
        "Sample watcher started (interval=%ss, host=%s)",
        getattr(settings, "samples_watch_interval_seconds", 60),
        settings.remote_host or "<unset>",
    )


async def stop_sample_watcher(app) -> None:
    task: Optional[asyncio.Task] = getattr(app.state, "sample_watch_task", None)
    if task:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


async def _watch_loop() -> None:
    settings = get_settings()
    interval = max(10, int(getattr(settings, "samples_watch_interval_seconds", 60) or 60))
    while True:
        try:
            # Run blocking DB/SSH work in a worker thread to keep the event loop responsive.
            await asyncio.to_thread(_scan_once)
        except Exception as e:
            log.exception("Sample watcher iteration failed: %s", e)
        await asyncio.sleep(interval)


def _scan_once() -> None:
    settings = get_settings()
    grace_seconds = max(0, int(getattr(settings, "samples_watch_pipeline_grace_seconds", 300) or 300))

    # 2) For pools in 'pipeline', find processing samples and mark complete when absent
    db = SessionLocal()
    lock_acquired = False
    try:
        # Leader lock: only one worker should run the watcher loop at a time.
        # Advisory locks are process-scoped and auto-release on connection close.
        got_lock = db.execute(text("SELECT pg_try_advisory_lock(982343)")).scalar()
        if not got_lock:
            return
        lock_acquired = True

        # Only the lock owner should perform remote queue polling.
        try:
            res = remote_exec('squeue -h -o %j')
        except RemoteSubmitError as e:
            log.warning("Sample watcher: remote unavailable: %s", e)
            return
        if not res.get("ok"):
            log.debug("Sample watcher: remote not enabled/misconfigured: %s", res)
            return
        jobs_stdout = (res.get("stdout") or "")

        pools = db.execute(
            text(
                """
                SELECT
                    p.id,
                    p.pool_code,
                    COALESCE(st.pipeline_at, p.created_at) AS pipeline_since
                FROM mdx.pools p
                LEFT JOIN LATERAL (
                    SELECT al.created_at AS pipeline_at
                    FROM mdx.audit_logs al
                    WHERE al.entity_type = 'pool'
                      AND al.entity_id = p.id
                      AND al.action = 'status_update'
                      AND COALESCE(al.details->>'to', '') = 'pipeline'
                    ORDER BY al.created_at DESC
                    LIMIT 1
                ) st ON TRUE
                WHERE p.status = 'pipeline'::mdx.pool_status
                """
            )
        ).mappings().all()
        if not pools:
            return
        # End the read-only transaction before remote IO to avoid idle-in-transaction.
        db.rollback()

        for p in pools:
            pid = int(p["id"])
            pipeline_since = p.get("pipeline_since")
            if pipeline_since is not None:
                # Guard against queue submission lag: wait a short grace period
                # after the pool transitions to pipeline before checking sample jobs.
                now_utc = datetime.now(timezone.utc)
                try:
                    elapsed = (now_utc - pipeline_since).total_seconds()
                except Exception:
                    elapsed = grace_seconds
                if elapsed < grace_seconds:
                    log.debug(
                        "Sample watcher: skipping pool %s during pipeline grace window (%ss/%ss)",
                        p.get("pool_code"),
                        int(elapsed),
                        grace_seconds,
                    )
                    continue
            # samples currently processing
            rows = db.execute(
                text(
                    """
                    SELECT id, molecular_sample_id, ngs_sample_name
                    FROM mdx.samples
                    WHERE pool_id = :pid AND status = 'processing'::mdx.sample_status
                    """
                ),
                {"pid": pid},
            ).mappings().all()
            if not rows:
                continue

            for r in rows:
                sid_label = (
                    (r.get("molecular_sample_id") or "").strip()
                    or (r.get("ngs_sample_name") or "").strip()
                    or str(r.get("id"))
                )
                # Not robust substring matching; improved later with job naming API posts
                present = sid_label and (sid_label in jobs_stdout)
                if not present:
                    # Mark complete and stamp completed_at.
                    # Guard with status='processing' so this transition is idempotent
                    # even if multiple watcher workers race.
                    updated = db.execute(
                        text(
                            "UPDATE mdx.samples "
                            "SET status='complete'::mdx.sample_status, completed_at = NOW() "
                            "WHERE id = :sid AND status='processing'::mdx.sample_status"
                        ),
                        {"sid": int(r["id"])},
                    )
                    if updated.rowcount == 0:
                        continue
                    try:
                        det = {
                            "action": "sample_complete",
                            "by": "watcher",
                            "reason": "absent_from_queue",
                            "sample_id": int(r["id"]),
                            "label": sid_label,
                        }
                        db.execute(
                            text(
                                "INSERT INTO mdx.audit_logs (user_id, entity_type, entity_id, action, details) "
                                "VALUES (NULL, 'sample', :sid, 'watcher_sample_complete', CAST(:det AS jsonb))"
                            ),
                            {"sid": int(r["id"]), "det": __import__("json").dumps(det)},
                        )
                    except Exception:
                        pass
            db.commit()
    finally:
        if lock_acquired:
            try:
                # Clear failed transaction state before unlock attempt.
                db.rollback()
            except Exception:
                pass
            try:
                db.execute(text("SELECT pg_advisory_unlock(982343)"))
            except Exception:
                log.exception("Sample watcher: failed to release advisory lock")
        db.close()
