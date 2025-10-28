from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Form
from sqlalchemy import text
from sqlalchemy.orm import Session

from ..db import get_db
from ..security.auth import require_auth
from ..templates import templates
from ..security.csrf import CSRF_COOKIE_NAME


router = APIRouter(tags=["pages"])


@router.get("/")
def home(request: Request, user = Depends(require_auth), db: Session = Depends(get_db)):
    # Minimal landing page: pools summary view.
    rows = db.execute(text("SELECT * FROM v_pool_summary ORDER BY pool_code LIMIT 50"))
    pools = [dict(r._mapping) for r in rows]
    return templates.TemplateResponse("home.html", {"request": request, "user": user, "pools": pools})


@router.get("/pools/{pool_id}")
def pool_detail(pool_id: int, request: Request, user = Depends(require_auth), db: Session = Depends(get_db)):
    # Fetch pool metadata
    pool_row = db.execute(
        text("SELECT id, pool_code, name FROM pools WHERE id = :pid"),
        {"pid": pool_id},
    ).mappings().first()
    if not pool_row:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="Pool not found")

    # Fetch samples for this pool
    rows = db.execute(
        text(
            """
            SELECT *
            FROM v_pool_samples
            WHERE pool_id = :pid
            ORDER BY updated_at DESC
            LIMIT 200
            """
        ),
        {"pid": pool_id},
    )
    samples = [dict(r._mapping) for r in rows]

    return templates.TemplateResponse(
        "pool_detail.html",
        {"request": request, "user": user, "pool": dict(pool_row), "samples": samples},
    )


@router.get("/samples/{sample_id}")
def sample_detail(sample_id: int, request: Request, user = Depends(require_auth), db: Session = Depends(get_db)):
    # Load sample detail from the view
    row = db.execute(text("SELECT * FROM v_sample_detail WHERE id = :sid"), {"sid": sample_id}).mappings().first()
    if not row:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="Sample not found")

    # Latest QC outcome if present
    qc_row = db.execute(
        text(
            """
            SELECT qc_outcome, role, qc_at, coalesce(qc_by_name, 'Unknown') AS qc_by_name
            FROM mdx.qc_events
            WHERE sample_id = :sid
            ORDER BY qc_at DESC
            LIMIT 1
            """
        ),
        {"sid": sample_id},
    ).mappings().first()

    return templates.TemplateResponse(
        "sample_detail.html",
        {"request": request, "user": user, "sample": dict(row), "latest_qc": dict(qc_row) if qc_row else None},
    )


@router.post("/samples/{sample_id}/qc")
def sample_qc_update(
    sample_id: int,
    request: Request,
    outcome: str = Form(...),  # expected 'pass' or 'fail'
    notes: str | None = Form(None),
    db: Session = Depends(get_db),
    user = Depends(require_auth),
):
    # Basic CSRF check (form or header)
    cookie_token = request.cookies.get(CSRF_COOKIE_NAME)
    header_token = request.headers.get("X-CSRF-Token")
    form_token = request.form()._dict.get("csrf_token") if hasattr(request, "form") else None
    candidate = header_token or form_token
    if not cookie_token or not candidate or cookie_token != candidate:
        from fastapi import HTTPException
        raise HTTPException(status_code=403, detail="CSRF validation failed")

    # Validate outcome value
    outcome = outcome.lower()
    if outcome not in ("pass", "fail"):
        from fastapi import HTTPException
        raise HTTPException(status_code=400, detail="Invalid QC outcome")

    # Fetch sample's run id and a display name for the user
    srow = db.execute(text("SELECT id, run_id FROM mdx.samples WHERE id = :sid"), {"sid": sample_id}).mappings().first()
    if not srow:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="Sample not found")

    # Insert qc_event and an audit log
    db.execute(
        text(
            """
            INSERT INTO mdx.qc_events (sample_id, run_id, role, qc_by_user_id, qc_by_name, qc_outcome, notes)
            VALUES (:sid, :run_id, 'checker', :uid, :uname, :outcome::mdx.overall_call, :notes)
            """
        ),
        {
            "sid": sample_id,
            "run_id": srow["run_id"],
            "uid": user["id"],
            "uname": f"{user.get('first_name','') or ''} {user.get('last_name','') or ''}".strip() or user.get("email"),
            "outcome": outcome,
            "notes": notes,
        },
    )

    db.execute(
        text(
            """
            INSERT INTO mdx.audit_logs (user_id, entity_type, entity_id, action, details)
            VALUES (:uid, 'sample', :sid, 'qc_event', jsonb_build_object('outcome', :outcome, 'notes', :notes))
            """
        ),
        {"uid": user["id"], "sid": sample_id, "outcome": outcome, "notes": notes},
    )

    from fastapi.responses import RedirectResponse
    return RedirectResponse(url=f"/samples/{sample_id}", status_code=303)
