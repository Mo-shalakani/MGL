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
            _scan_once()
        except Exception as e:
            log.exception("Pipeline watcher iteration failed: %s", e)
        await asyncio.sleep(interval)


def _scan_once() -> None:
    settings = get_settings()

    # 1) Fetch current job names once.
    try:
        res = remote_exec('squeue -h -o %j')
    except RemoteSubmitError as e:
        log.warning("Pipeline watcher: remote unavailable: %s", e)
        return
    if not res.get("ok"):
        log.debug("Pipeline watcher: remote not enabled or not configured: %s", res)
        return
    jobs_stdout = (res.get("stdout") or "")

    # 2) For each pool in 'pipeline': if all samples complete and no pool job present,
    #    import MultiQC+coverage and advance.
    db = SessionLocal()
    try:
        rows = db.execute(text("SELECT id, pool_code FROM mdx.pools WHERE status = 'pipeline'::mdx.pool_status")).mappings().all()
        if not rows:
            return

        for r in rows:
            pid = int(r["id"]) ; pool_code = r["pool_code"]
            # Are there any processing samples left?
            processing = db.execute(
                text("SELECT 1 FROM mdx.samples WHERE pool_id=:pid AND status='processing'::mdx.sample_status LIMIT 1"),
                {"pid": pid},
            ).first()
            if processing:
                continue

            # If any running job name contains the Pool_ID, consider MultiQC still running
            if pool_code and (pool_code in jobs_stdout):
                log.debug("Pool %s: MultiQC/job present; waiting", pool_code)
                continue

            # Import MultiQC + coverage and advance status
            try:
                req = PoolImportRequest(
                    pool_code=pool_code,
                    import_multiqc=True,
                    import_coverage=True,
                    advance_status=True,
                )
                import_pool(req, db=db, x_api_key=settings.api_key)
                db.commit()
                log.info("Pool %s: imported MultiQC/coverage and advanced to completed", pool_code)
            except Exception:
                db.rollback()
                log.exception("Pool %s: import/advance failed", pool_code)
    finally:
        db.close()
