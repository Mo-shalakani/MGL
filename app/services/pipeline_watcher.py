from __future__ import annotations

"""
Pipeline completion watcher

Teaching note:
- Polls a remote SLURM queue over SSH at a fixed interval.
- For now, it looks for any running jobs matching the name pattern "hello".
- If no matching jobs are found, we advance all pools in 'pipeline' to 'completed'.
- Later, we can change the pattern to the pool code (e.g., "Pool_XXXX") and
  check per-pool instead of globally.
"""

import asyncio
import logging
from typing import Optional

from sqlalchemy import text

from ..config import get_settings
from ..db import SessionLocal
from ..routes.api_pools import update_pool_status, PoolStatusUpdate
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

    # 1) Are there any matching jobs? Check for Slurm jobs named with the MGL_ prefix.
    #    The pipeline wrapper submits with job name MGL_<Pool_ID> when using sbatch.
    try:
        res = remote_exec("squeue -o %j | grep -E '^MGL_'")
    except RemoteSubmitError as e:
        log.warning("Pipeline watcher: remote unavailable: %s", e)
        return

    if not res.get("ok"):
        log.debug("Pipeline watcher: remote not enabled or not configured: %s", res)
        return

    any_jobs = res.get("code", 1) == 0 and bool((res.get("stdout") or "").strip())

    # 2) If there are running jobs, do nothing this iteration.
    if any_jobs:
        log.debug("Pipeline watcher: matching jobs present; deferring completion")
        return

    # 3) No matching jobs: for each pool in 'pipeline', import MultiQC/coverage
    #    and advance to 'completed' (handled by the import API).
    db = SessionLocal()
    try:
        rows = db.execute(
            text("SELECT pool_code FROM mdx.pools WHERE status = 'pipeline'::mdx.pool_status")
        ).mappings().all()
        if not rows:
            return

        for r in rows:
            pool_code = r["pool_code"]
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
