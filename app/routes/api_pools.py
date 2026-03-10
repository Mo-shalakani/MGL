from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException, status
from pydantic import BaseModel
from typing import Optional
from sqlalchemy import text
from sqlalchemy.orm import Session

from ..db import get_db
from ..config import get_settings
from ..services.remote_runner import submit_pool_script, remote_exec, RemoteSubmitError
from ..config import get_settings
from pathlib import Path
import os


router = APIRouter(prefix="/api/pools", tags=["pools"])


def _require_api_key(x_api_key: Optional[str]) -> None:
    settings = get_settings()
    expected = getattr(settings, "api_key", None) or "dev-api-key"
    if x_api_key != expected:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid API key")


ALLOWED_POOL_STATUSES = {"sequencing", "pipeline", "completed", "failed"}
ALLOWED_TRANSITIONS = {
    "sequencing": {"pipeline", "failed"},
    "pipeline": {"completed", "failed"},
    "completed": set(),
    "failed": set(),
}


class PoolStatusUpdate(BaseModel):
    status: str
    reason: Optional[str] = None
    force: bool = False


@router.patch("/{pool_code}/status")
def update_pool_status(
    pool_code: str,
    body: PoolStatusUpdate,
    db: Session = Depends(get_db),
    x_api_key: Optional[str] = Header(None),
):
    """Update a pool's status with transition validation and audit logging.

    Allowed statuses: sequencing, pipeline, completed, failed.
    Transitions:
      sequencing -> pipeline|failed
      pipeline   -> completed|failed
      completed  -> (no forward transitions)
      failed     -> (no forward transitions)

    Idempotent: setting to the current value is OK (no-op but audited).
    """
    _require_api_key(x_api_key)

    new_status = (body.status or "").lower()
    if new_status not in ALLOWED_POOL_STATUSES:
        raise HTTPException(status_code=422, detail=f"Invalid status: {body.status}")

    # Lock the pool row to serialize concurrent transitions. This prevents
    # duplicate side-effects (e.g., submitting the same pipeline twice).
    row = db.execute(
        text("SELECT id, status::text AS status FROM mdx.pools WHERE pool_code=:c FOR UPDATE"),
        {"c": pool_code},
    ).mappings().first()
    if not row:
        raise HTTPException(status_code=404, detail="Pool not found")
    pool_id = int(row["id"])
    current = (row["status"] or "").lower()

    remote_submission: dict | None = None
    if new_status != current:
        allowed = ALLOWED_TRANSITIONS.get(current, set())
        if not body.force and new_status not in allowed:
            raise HTTPException(
                status_code=409,
                detail=f"Invalid transition {current} -> {new_status}",
            )
        # Apply status update
        db.execute(
            text("UPDATE mdx.pools SET status = CAST(:s AS mdx.pool_status) WHERE id=:pid"),
            {"s": new_status, "pid": pool_id},
        )
        # If transitioning sequencing -> pipeline, attempt remote submission
        if current == "sequencing" and new_status == "pipeline":
            try:
                # Fetch pipeline type stored on the pool (used by remote wrapper)
                prow = db.execute(text("SELECT pipeline FROM mdx.pools WHERE id=:pid"), {"pid": pool_id}).mappings().first()
                pipeline_type = (prow.get("pipeline") if prow else None)
                # Guard against duplicate submission when a previous worker already
                # submitted the job but crashed/restarted before status/audit commit.
                queue = remote_exec("squeue -h -o %j")
                if queue.get("ok") and pool_code and (pool_code in (queue.get("stdout") or "")):
                    remote_submission = {"ok": True, "skipped": True, "reason": "job_already_running"}
                else:
                    remote_submission = submit_pool_script(pool_code, pipeline_type=pipeline_type)
            except RemoteSubmitError as e:
                remote_submission = {"ok": False, "error": str(e)}

            # Generate genelist files for ALL samples in this pool under analysis_root
            try:
                settings = get_settings()
                analysis_root = Path(settings.analysis_root)
                vp_dir = analysis_root / str(pool_code) / "vPanels"
                vp_dir.mkdir(parents=True, exist_ok=True)
                # Mirror output under 001.reports/<Pool_ID>/vPanels for downstream tools
                rep_root = Path(settings.report_formatter_root.rstrip("/")) / "001.reports"
                rep_dir = rep_root / str(pool_code) / "vPanels"
                rep_dir.mkdir(parents=True, exist_ok=True)
                # Collect samples + vpanel genes
                rows = db.execute(
                    text(
                        """
                        SELECT s.id, s.molecular_sample_id, s.ngs_sample_name,
                               s.vpanel AS vpanel_text,
                               vp.name AS vp_name, vp.version AS vp_version, vp.genes AS vp_genes
                        FROM mdx.samples s
                        LEFT JOIN mdx.vpanels vp ON vp.id = s.vpanel_id
                        WHERE s.pool_id = :pid
                        ORDER BY s.id
                        """
                    ),
                    {"pid": pool_id},
                ).mappings().all()
                results: list[dict] = []
                for r in rows:
                    sid = (
                        (r.get("molecular_sample_id") or "").strip()
                        or (r.get("ngs_sample_name") or "").strip()
                        or str(r.get("id"))
                    )
                    genes = r.get("vp_genes") or []
                    # Build vpanel label with version when available, as a single joined token (no spaces)
                    import re as _re
                    name = (r.get("vp_name") or "").strip()
                    ver = (r.get("vp_version") or "").strip()
                    txt = (r.get("vpanel_text") or "").strip()
                    if name and ver:
                        vlabel = f"{name}v{ver}"
                    elif _re.search(r"(?i)\bv\d", txt):
                        vlabel = txt
                    else:
                        vlabel = txt or "vpanel"
                    vlabel = _re.sub(r"\s+", "", vlabel)
                    # Always create file; write genes if present
                    out_fp = vp_dir / f"{sid}.{vlabel}.genelist"
                    rep_fp = rep_dir / f"{sid}.{vlabel}.genelist"
                    ok = True
                    err_msgs: list[str] = []
                    try:
                        with out_fp.open("w", encoding="utf-8") as fh:
                            for g in genes:
                                if g:
                                    fh.write(str(g).strip() + "\n")
                    except Exception as e:
                        ok = False
                        err_msgs.append(f"analysis:{e}")
                    try:
                        with rep_fp.open("w", encoding="utf-8") as fh:
                            for g in genes:
                                if g:
                                    fh.write(str(g).strip() + "\n")
                    except Exception as e:
                        ok = False
                        err_msgs.append(f"reports:{e}")
                    results.append({
                        "sample": sid,
                        "ok": ok,
                        **({"error": "; ".join(err_msgs)} if err_msgs else {}),
                    })
                # Audit compact summary: counts and failed items
                failures = [
                    {"sample": x.get("sample"), "error": x.get("error")}
                    for x in results if not x.get("ok")
                ]
                det = _json_dumps({
                    "action": "genelist_export",
                    "pool_code": pool_code,
                    "output_dir": str(vp_dir),
                    "mirror_output_dir": str(rep_dir),
                    "count": len(results),
                    "files_written": sum(1 for x in results if x.get("ok")),
                    "failed_count": len(failures),
                    "failures": failures[:20],  # cap to keep entry compact
                })
                db.execute(
                    text(
                        "INSERT INTO mdx.audit_logs (user_id, entity_type, entity_id, action, details) "
                        "VALUES (NULL, 'pool', :pid, 'genelist_export', CAST(:det AS jsonb))"
                    ),
                    {"pid": pool_id, "det": det},
                )
            except Exception as _e:
                # Don't fail status update on IO errors; write a failure audit
                try:
                    det = _json_dumps({
                        "action": "genelist_export",
                        "pool_code": pool_code,
                        "ok": False,
                        "error": str(_e),
                    })
                    db.execute(
                        text(
                            "INSERT INTO mdx.audit_logs (user_id, entity_type, entity_id, action, details) "
                            "VALUES (NULL, 'pool', :pid, 'genelist_export', CAST(:det AS jsonb))"
                        ),
                        {"pid": pool_id, "det": det},
                    )
                except Exception:
                    pass

            # Persist a compact audit entry for pipeline submission.
            # Teaching note:
            # - Keep success payloads minimal to reduce audit bloat.
            # - Include short tails only when submission failed to aid debugging.
            try:
                if remote_submission is not None:
                    rs = remote_submission or {}
                    stdout = (rs.get("stdout") or "")
                    stderr = (rs.get("stderr") or "")
                    ok = bool(rs.get("ok"))
                    debug_payload = {
                        "stdout_len": len(stdout),
                        "stderr_len": len(stderr),
                    }
                    if not ok:
                        debug_payload["stdout_tail"] = stdout[-512:] if stdout else ""
                        debug_payload["stderr_tail"] = stderr[-512:] if stderr else ""
                    det = _json_dumps({
                        "action": "pipeline_submit",
                        "ok": ok,
                        "job_id": rs.get("job_id"),
                        **debug_payload,
                    })
                    db.execute(
                        text(
                            "INSERT INTO mdx.audit_logs (user_id, entity_type, entity_id, action, details) "
                            "VALUES (NULL, 'pool', :pid, 'pipeline_submit', CAST(:det AS jsonb))"
                        ),
                        {"pid": pool_id, "det": det},
                    )
            except Exception:
                # Non-fatal: do not block status update on audit issues
                pass

    # Audit log (record even if idempotent)
    details = {
        "from": current,
        "to": new_status,
        "reason": body.reason,
        "by": "api",
        "force": bool(body.force),
    }
    db.execute(
        text(
            """
            INSERT INTO mdx.audit_logs (user_id, entity_type, entity_id, action, details)
            VALUES (NULL, 'pool', :pid, 'status_update', CAST(:det AS jsonb))
            """
        ),
        {"pid": pool_id, "det": _json_dumps(details)},
    )

    db.commit()
    return {"ok": True, "pool_code": pool_code, "status": new_status, "remote_submission": remote_submission}


def _json_dumps(obj):
    import json, math
    def san(x):
        if isinstance(x, float):
            return x if math.isfinite(x) else None
        if isinstance(x, dict):
            return {k: san(v) for k, v in x.items()}
        if isinstance(x, list):
            return [san(v) for v in x]
        if isinstance(x, str) and x.lower() in ("nan","inf","infinity","+inf","+infinity","-inf","-infinity"):
            return None
        return x
    return json.dumps(san(obj), separators=(",", ":"), allow_nan=False)


@router.post("/{pool_code}/reset")
def force_reset_pool(
    pool_code: str,
    db: Session = Depends(get_db),
    x_api_key: Optional[str] = Header(None),
):
    """Force-reset a pool regardless of status.

    Behavior matches the UI 'delete' (now reset) semantics:
    - Keep the pool row (preserve Pool_ID)
    - Delete all samples for the pool
    - Delete all runs linked to the pool
    - Reset pool fields: run_folder_id=NULL, pipeline=NULL, status='sequencing', name=pool_code if blank
    """
    _require_api_key(x_api_key)

    row = db.execute(
        text("SELECT id FROM mdx.pools WHERE pool_code=:c"),
        {"c": pool_code},
    ).mappings().first()
    if not row:
        raise HTTPException(status_code=404, detail="Pool not found")
    pool_id = int(row["id"])

    # Delete samples and runs
    db.execute(text("DELETE FROM mdx.samples WHERE pool_id = :pid"), {"pid": pool_id})
    db.execute(text("DELETE FROM mdx.runs WHERE pool_id = :pid"), {"pid": pool_id})
    # Reset pool fields
    # Prefer to also clear multiqc_submitted_at if the column exists (to allow re-submission).
    try:
        db.execute(
            text(
                "UPDATE mdx.pools SET run_folder_id = NULL, pipeline = NULL, status = 'sequencing'::mdx.pool_status, "
                "name = COALESCE(NULLIF(name, ''), pool_code), multiqc_submitted_at = NULL WHERE id = :pid"
            ),
            {"pid": pool_id},
        )
    except Exception:
        # Fallback for older schemas without multiqc_submitted_at
        db.execute(
            text(
                "UPDATE mdx.pools SET run_folder_id = NULL, pipeline = NULL, status = 'sequencing'::mdx.pool_status, "
                "name = COALESCE(NULLIF(name, ''), pool_code) WHERE id = :pid"
            ),
            {"pid": pool_id},
        )
    # Audit
    det = _json_dumps({"by": "api", "action": "force_reset_pool"})
    db.execute(
        text(
            "INSERT INTO mdx.audit_logs (user_id, entity_type, entity_id, action, details) "
            "VALUES (NULL, 'pool', :pid, 'reset_pool', CAST(:det AS jsonb))"
        ),
        {"pid": pool_id, "det": det},
    )
    db.commit()

    return {"ok": True, "pool_code": pool_code, "reset": True}
