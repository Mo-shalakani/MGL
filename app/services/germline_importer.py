from __future__ import annotations

"""
Germline importer service

Teaching note:
- Encapsulates the logic to push a completed germline pool to the external
  Reporter API. Supports a dry-run mode that writes the JSON body used for
  add_new_run into the 001.reports tree so you can review it without making
  external calls.
- Keeps network IO, payload building, and DB writes separated for clarity.
"""

import json
import os
from dataclasses import dataclass
from datetime import timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests
from sqlalchemy import text

from ..config import get_settings
from ..db import SessionLocal


@dataclass
class ImportResult:
    ok: bool
    pool_code: str
    run_name: str
    file_path: Optional[str] = None
    external_run_id: Optional[str] = None
    error: Optional[str] = None
    samples_total: int = 0
    samples_with_trial: int = 0


def _choose_sample_id(row: dict) -> str:
    return (
        (row.get("molecular_sample_id") or "").strip()
        or (row.get("ngs_sample_name") or "").strip()
        or str(row.get("id"))
    )


def _vpanel_label(row: dict) -> str:
    """Build a vpanel label like 'CRCv5.1' from name+version, falling back to free-text.

    - Removes spaces.
    - If samples.vpanel free-text already has a version suffix (like v5.1), keep it.
    """
    import re
    name = (row.get("vp_name") or "").strip()
    ver = (row.get("vp_version") or "").strip()
    txt = (row.get("vpanel_text") or "").strip()
    label = ""
    if name and ver:
        label = f"{name}v{ver}"
    else:
        if re.search(r"(?i)\bv\d", txt):
            label = txt
        else:
            label = txt or (name + ("v" + ver if ver else ""))
    return re.sub(r"\s+", "", label)


def _iso_date(date_val) -> str:
    """Return YYYY-MM-DD from a datetime/date, defaulting to today if missing."""
    from datetime import datetime, date
    if isinstance(date_val, datetime):
        return date_val.astimezone(timezone.utc).date().isoformat()
    if isinstance(date_val, date):
        return date_val.isoformat()
    return datetime.now(timezone.utc).date().isoformat()


def _login(base: str, username: str, password: str, timeout: int) -> str:
    """Login and return a Bearer token string.

    Tries common token field names; raises on failure.
    """
    url = base.rstrip("/") + "/login"
    resp = requests.post(url, json={"username": username, "password": password}, timeout=timeout)
    resp.raise_for_status()
    try:
        data = resp.json()
    except Exception:
        # If server returns a bare token string
        tok = (resp.text or "").strip()
        if tok:
            return tok
        raise
    # Common token field fallbacks
    for k in ("token", "access_token", "accessToken", "jwt", "id_token"):
        v = data.get(k)
        if isinstance(v, str) and v:
            return v
    # If body itself is a token string
    if isinstance(data, str) and data:
        return data
    raise RuntimeError("Login succeeded but token not found in response")


def _resolve_trial_ids(base: str, token: Optional[str], timeout: int, labels: List[str]) -> Dict[str, Optional[str]]:
    """Resolve external vpanel ids (trial_id) by label using /vpanels?name="Label".

    Returns a mapping {label: trial_id or None}.
    """
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    out: Dict[str, Optional[str]] = {}
    for label in labels:
        try:
            url = base.rstrip("/") + "/vpanels"
            # 1) First try plain name (no quotes)
            resp1 = requests.get(url, params={"name": label}, headers=headers, timeout=timeout)
            resp1.raise_for_status()
            arr = resp1.json() if resp1.content else []
            vid: Optional[str] = None
            if isinstance(arr, list) and arr:
                match = next((x for x in arr if (x.get("name") or "") == label), None)
                rec = match or arr[0]
                val = rec.get("id")
                vid = str(val) if val is not None else None
            # 2) If not found, try raw-quoted pattern name="Label" (no percent-encoding)
            if not vid:
                qurl = f"{url}?name=\"{label}\""
                resp2 = requests.get(qurl, headers=headers, timeout=timeout)
                resp2.raise_for_status()
                arr2 = resp2.json() if resp2.content else []
                if isinstance(arr2, list) and arr2:
                    match2 = next((x for x in arr2 if (x.get("name") or "") == label), None)
                    rec2 = match2 or arr2[0]
                    val2 = rec2.get("id")
                    vid = str(val2) if val2 is not None else None
            out[label] = vid
        except Exception:
            out[label] = None
    return out


def import_germline_for_pool(pool_id: int, pool_code: str, user_id: Optional[int]) -> ImportResult:
    """Main entry: import a completed germline pool to external Reporter.

    Behavior:
    - Loads run and sample details from DB.
    - Resolves trial_id per sample from external vpanel endpoint.
    - In dry-run: writes JSON payload to file and audits; no POST.
    - In live mode: performs POST /add_new_run, updates per-sample last-import fields, audits summary.
    """
    settings = get_settings()
    reports_root = Path(settings.report_formatter_root.rstrip("/")) / "001.reports" / pool_code / "imports"
    reports_root.mkdir(parents=True, exist_ok=True)

    with SessionLocal() as db:
        # Load run (most recent for this pool)
        run = db.execute(
            text(
                "SELECT id, run_name, set_up_date FROM mdx.runs WHERE pool_id=:pid ORDER BY set_up_date DESC NULLS LAST, id DESC LIMIT 1"
            ),
            {"pid": pool_id},
        ).mappings().first()
        if not run:
            # Audit and bail
            det = json.dumps({"action": "germline_import", "ok": False, "reason": "no_run_for_pool"})
            db.execute(
                text("INSERT INTO mdx.audit_logs (user_id, entity_type, entity_id, action, details) VALUES (:uid, 'pool', :pid, 'germline_import_error', CAST(:det AS jsonb))"),
                {"uid": user_id, "pid": pool_id, "det": det},
            )
            db.commit()
            return ImportResult(ok=False, pool_code=pool_code, run_name="", error="No run found for pool")

        run_name = run.get("run_name") or pool_code
        set_up_date = _iso_date(run.get("set_up_date"))

        # Load samples with vpanel info
        rows = db.execute(
            text(
                """
                SELECT s.id, s.molecular_sample_id, s.ngs_sample_name, s.sample_name_t, s.sample_name_n,
                       s.tumour_type, s.tumour_content, s.coverage, s.min_freq, s.min_alt, s.amp, s.del,
                       s.vpanel AS vpanel_text, s.vpanel_id,
                       vp.name AS vp_name, vp.version AS vp_version
                FROM mdx.samples s
                LEFT JOIN mdx.vpanels vp ON vp.id = s.vpanel_id
                WHERE s.pool_id = :pid
                ORDER BY s.id
                """
            ),
            {"pid": pool_id},
        ).mappings().all()

        # Build label set, resolve trial ids (do network lookups also in dry-run for fidelity)
        labels = sorted({(_vpanel_label(r) or "").strip() for r in rows if r})
        label_to_trial: Dict[str, Optional[str]] = {}

        token: Optional[str] = None
        do_network = True  # allow lookups in dry-run; skip only the final POST
        if do_network:
            try:
                token = _login(settings.external_api_base_url, settings.external_api_username, settings.external_api_password, settings.external_api_timeout_seconds)
            except Exception:
                token = None
            if labels:
                label_to_trial = _resolve_trial_ids(settings.external_api_base_url, token, settings.external_api_timeout_seconds, labels)

        # Build request body for add_new_run
        body_samples: List[Dict[str, Any]] = []
        samples_with_trial = 0
        missing: List[Dict[str, Any]] = []
        plan_samples: List[Dict[str, Any]] = []
        import re as _rebase
        for r in rows:
            sid = _choose_sample_id(r)
            vlabel = _vpanel_label(r)
            trial_id = (label_to_trial.get(vlabel) if vlabel else None)
            # Special-case: if the vpanel represents an allowed panel not stored externally,
            # set trial_id to 0 and treat as resolved.
            base_lbl = _rebase.sub(r"v\d.*$", "", vlabel or "", flags=_rebase.I)
            base_norm = (base_lbl or "").strip().lower()
            if (not trial_id) and base_norm in {"rmh200solid", "haemonc"}:
                trial_id = "0"
            if trial_id:
                samples_with_trial += 1
            else:
                missing.append({
                    "sample": sid,
                    "ngs_sample_name": r.get("ngs_sample_name") or sid,
                    "vpanel_label": vlabel,
                })
            plan_samples.append({
                "sample": sid,
                "ngs_sample_name": r.get("ngs_sample_name") or sid,
                "vpanel_label": vlabel,
                "trial_id": (str(trial_id) if trial_id is not None else None),
                "method": ("special_case" if base_norm in {"rmh200solid", "haemonc"} else "lookup"),
            })
            item: Dict[str, Any] = {
                "molecular_sample_id": sid,
                "ngs_sample_name": r.get("ngs_sample_name") or sid,
                "sample_name_t": r.get("sample_name_t") or r.get("ngs_sample_name") or sid,
                "sample_name_n": r.get("sample_name_n") or r.get("ngs_sample_name") or sid,
                "tumour_type": (r.get("tumour_type") or "0|any"),
                "tumour_content": float(r.get("tumour_content") or 0.5),
                "coverage": float(r.get("coverage") or 0.85),
                "min_freq": float(r.get("min_freq") or 0.01),
                "min_alt": int(r.get("min_alt") or 5),
                "CNV_threshold": 2,
            }
            # Always include CNV amplitude/deletion with defaults if DB values are missing
            amp_val = r.get("amp")
            del_val = r.get("del")
            item["amp"] = (float(amp_val) if amp_val is not None else 2.5)
            item["del"] = (float(del_val) if del_val is not None else 0.5)
            if trial_id is not None:
                item["trial_id"] = str(trial_id)
            body_samples.append(item)

        req_body = {
            "run_name": run_name,
            "set_up_date": set_up_date,
            "ngs_pool_id": pool_code,
            "pipeline": settings.germline_import_pipeline_value,
            "panel_id": settings.external_panel_id,
            "analysed": settings.external_analysed_value,
            "samples": body_samples,
        }

        # Write audit start + per-sample plan
        start_det = json.dumps({
            "action": "germline_import_start",
            "pool_code": pool_code,
            "run_name": run_name,
            "samples": len(body_samples),
            "dry_run": bool(settings.external_api_dry_run),
        })
        db.execute(
            text("INSERT INTO mdx.audit_logs (user_id, entity_type, entity_id, action, details) VALUES (:uid, 'pool', :pid, 'germline_import_start', CAST(:det AS jsonb))"),
            {"uid": user_id, "pid": pool_id, "det": start_det},
        )
        plan_det = json.dumps({
            "action": "germline_import_plan",
            "pool_code": pool_code,
            "run_name": run_name,
            "samples": plan_samples,
        })
        db.execute(
            text("INSERT INTO mdx.audit_logs (entity_type, entity_id, action, details) VALUES ('pool', :pid, 'germline_import_plan', CAST(:det AS jsonb))"),
            {"pid": pool_id, "det": plan_det},
        )
        db.commit()

        # If any trial_id lookups failed: record fatal and stop (do not POST)
        if missing:
            miss_det = json.dumps({
                "action": "germline_import_failed_trial_lookup",
                "pool_code": pool_code,
                "run_name": run_name,
                "missing": missing,
                "resolved_count": samples_with_trial,
                "total": len(body_samples),
            })
            db.execute(
                text("INSERT INTO mdx.audit_logs (entity_type, entity_id, action, details) VALUES ('pool', :pid, 'germline_import_failed_trial_lookup', CAST(:det AS jsonb))"),
                {"pid": pool_id, "det": miss_det},
            )
            db.commit()
            # In dry-run mode, still write the JSON so the payload can be inspected
            ts = __import__("datetime").datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%SZ")
            out_fp = reports_root / f"{run_name}__add_new_run__{ts}.json"
            try:
                with out_fp.open("w", encoding="utf-8") as fh:
                    json.dump(req_body, fh, indent=2, ensure_ascii=False)
            except Exception:
                out_fp = None
            det = json.dumps({
                "action": "germline_import_dry_run" if settings.external_api_dry_run else "germline_import_aborted",
                "pool_code": pool_code,
                "run_name": run_name,
                "file_path": (str(out_fp) if out_fp else None),
                "samples": len(body_samples),
                "samples_with_trial": samples_with_trial,
                "aborted": True,
                "reason": "missing_trial_ids",
            })
            db.execute(
                text("INSERT INTO mdx.audit_logs (entity_type, entity_id, action, details) VALUES ('pool', :pid, 'germline_import_summary', CAST(:det AS jsonb))"),
                {"pid": pool_id, "det": det},
            )
            db.commit()
            return ImportResult(
                ok=False,
                pool_code=pool_code,
                run_name=run_name,
                file_path=(str(out_fp) if out_fp else None),
                samples_total=len(body_samples),
                samples_with_trial=samples_with_trial,
                error="missing_trial_ids",
            )

        # Dry-run: write JSON to file and audit
        ts = __import__("datetime").datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%SZ")
        out_fp = reports_root / f"{run_name}__add_new_run__{ts}.json"
        if settings.external_api_dry_run:
            with out_fp.open("w", encoding="utf-8") as fh:
                json.dump(req_body, fh, indent=2, ensure_ascii=False)
            det = json.dumps({
                "action": "germline_import_dry_run",
                "pool_code": pool_code,
                "run_name": run_name,
                "file_path": str(out_fp),
                "samples": len(body_samples),
                "samples_with_trial": samples_with_trial,
            })
            db.execute(
                text("INSERT INTO mdx.audit_logs (entity_type, entity_id, action, details) VALUES ('pool', :pid, 'germline_import_dry_run', CAST(:det AS jsonb))"),
                {"pid": pool_id, "det": det},
            )
            db.commit()
            return ImportResult(ok=True, pool_code=pool_code, run_name=run_name, file_path=str(out_fp), samples_total=len(body_samples), samples_with_trial=samples_with_trial)

        # Live mode: POST add_new_run
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        url = settings.external_api_base_url.rstrip("/") + "/add_new_run"
        resp = requests.post(url, headers=headers, json=req_body, timeout=settings.external_api_timeout_seconds)
        ok = resp.status_code < 300
        external_run_id: Optional[str] = None
        try:
            rj = resp.json() if resp.content else {}
            external_run_id = str(rj.get("id")) if isinstance(rj, dict) and rj.get("id") is not None else None
        except Exception:
            rj = {"text": (resp.text or "")[-2000:]}

        # Update last import fields per-sample and set status (best-effort; schema may not have columns yet)
        try:
            if ok:
                for r in rows:
                    vlabel = _vpanel_label(r)
                    trial_id = (label_to_trial.get(vlabel) if vlabel else None)
                    db.execute(
                        text(
                            "UPDATE mdx.samples SET last_import_trial_id = :tid, last_imported_at = NOW(), last_import_status = :st, last_import_external_run_id = :rid, status = 'imported'::sample_status WHERE id = :sid"
                        ),
                        {"tid": (int(trial_id) if (trial_id and trial_id.isdigit()) else None), "st": "ok", "rid": external_run_id, "sid": int(r.get("id"))},
                    )
                db.commit()
            else:
                for r in rows:
                    db.execute(
                        text("UPDATE mdx.samples SET last_import_status = :st, last_imported_at = NOW(), status = 'error'::sample_status WHERE id = :sid"),
                        {"st": f"http_{resp.status_code}", "sid": int(r.get("id"))},
                    )
                db.commit()
        except Exception:
            db.rollback()
            # Ignore schema errors silently; audit will still capture outcome

        # Audit response summary
        det = json.dumps({
            "action": "germline_import_submit",
            "pool_code": pool_code,
            "run_name": run_name,
            "ok": ok,
            "status": resp.status_code,
            "external_run_id": external_run_id,
            "response": (rj if isinstance(rj, dict) else {"body": rj})
        })
        db.execute(
            text("INSERT INTO mdx.audit_logs (entity_type, entity_id, action, details) VALUES ('pool', :pid, 'germline_import_summary', CAST(:det AS jsonb))"),
            {"pid": pool_id, "det": det},
        )
        db.commit()

        # Per-sample result echo (mirrors plan; external API does not return per-sample statuses)
        try:
            res_det = json.dumps({
                "action": "germline_import_result",
                "pool_code": pool_code,
                "run_name": run_name,
                "ok": ok,
                "samples": plan_samples,
            })
            db.execute(
                text("INSERT INTO mdx.audit_logs (entity_type, entity_id, action, details) VALUES ('pool', :pid, 'germline_import_result', CAST(:det AS jsonb))"),
                {"pid": pool_id, "det": res_det},
            )
            db.commit()
        except Exception:
            db.rollback()

        return ImportResult(ok=ok, pool_code=pool_code, run_name=run_name, external_run_id=external_run_id, samples_total=len(body_samples), samples_with_trial=samples_with_trial, error=None if ok else f"HTTP {resp.status_code}")
