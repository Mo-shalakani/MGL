from __future__ import annotations

"""
External Reporter importer service

Teaching note:
- Encapsulates the logic to push a completed pool (germline or somatic) to the
  external Reporter API. Supports a dry-run mode that writes the JSON body used
  for add_new_run into the 001.reports tree so you can review it without making
  external calls.
- Keeps network IO, payload building, and DB writes separated for clarity.
"""

import json
import os
import re
from dataclasses import dataclass
from datetime import timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests
from sqlalchemy import text

from ..config import get_settings
from ..db import SessionLocal
from .mcodes_resolver import format_mcodes_lookup_sample_id
from ..vpanel_labels import (
    preferred_vpanel_export_label,
    canonical_target_bed_base,
    resolve_vpanel_reference,
)


@dataclass
class ImportResult:
    ok: bool
    pool_code: str
    run_name: str
    file_path: Optional[str] = None
    external_run_id: Optional[str] = None
    error: Optional[str] = None
    samples_total: int = 0
    samples_with_vpanel: int = 0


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
    label = re.sub(r"\s+", "", label)
    return preferred_vpanel_export_label(name, ver, label)


def _normalize_external_import_vpanel(value: str) -> str:
    """Normalize known vpanel tokens to the external server contract.

    Teaching note:
    - Keep external-server naming quirks scoped to the importer so UI labels,
      DB values, and other integrations do not silently drift.
    """
    txt = re.sub(r"\s+", "", (value or "").strip())
    if not txt:
        return txt
    if txt == "GOSH_Cytopenia_MDS_BMF_AML_JMML_v1.2":
        return "GOSH_Cytopenia_MDS_BMF_AML_JMMLv1.2"
    if txt == "Lungv3.0Extendedv1.0":
        return "Lungv3.0Extended"
    return txt


def _somatic_panel_v3(value: str) -> Optional[str]:
    """Return forced v3 panel token for somatic exports when recognized."""
    import re
    val = (value or "").strip()
    if not val:
        return None
    m = re.search(r"(?i)\b(rmh200solid|haemonc)(?:v[\d.]+)?\b", val)
    if not m:
        return None
    base = m.group(1).lower()
    return "RMH200Solidv3" if base == "rmh200solid" else "Haemoncv3"


def _normalize_germline_galeas_vpanel(target_bed: str, vpanel: str) -> tuple[str, str]:
    """Normalize GaleasHereditary vpanel token for germline external imports.

    Rule requested by operations:
    - Only when target_bed and vpanel refer to the same GaleasHereditary base,
      convert vpanel token GaleasHereditaryv1.0 (or v1) to GaleasHereditary.
    - Leave target_bed unchanged.
    """
    import re

    def _parse(raw: str) -> tuple[Optional[str], Optional[str]]:
        txt = re.sub(r"\s+", "", (raw or "").strip())
        if not txt:
            return None, None
        m = re.match(r"(?i)^(galeashereditary)(?:v([0-9]+(?:\.[0-9]+)?))?$", txt)
        if not m:
            return None, None
        return "GaleasHereditary", (m.group(2) or "").strip() or None

    bed_base, _ = _parse(target_bed)
    vp_base, vp_ver = _parse(vpanel)
    if bed_base and vp_base and bed_base == vp_base and vp_ver and re.fullmatch(r"1(?:\.0+)?", vp_ver):
        return target_bed, "GaleasHereditary"
    return target_bed, vpanel


def _normalize_rmh200solidhrd_vpanel(vpanel: str) -> str:
    """Normalize RMH200SolidHRD vpanel tokens for external imports.

    Rule requested by operations:
    - Convert RMH200SolidHRDv1 / RMH200SolidHRDv1.0 to RMH200SolidHRD.
    - Keep other versions unchanged.
    """
    import re

    txt = re.sub(r"\s+", "", (vpanel or "").strip())
    if not txt:
        return vpanel
    m = re.match(r"(?i)^(rmh200solidhrd)(?:v([0-9]+(?:\.[0-9]+)?))?$", txt)
    if not m:
        return vpanel
    ver = (m.group(2) or "").strip()
    if ver and re.fullmatch(r"1(?:\.0+)?", ver):
        return "RMH200SolidHRD"
    return txt


def _panel_vaf_maps(db) -> tuple[dict[str, float], dict[str, float]]:
    """Return VAF lookups for supported panel families.

    Returns:
    - label_map: exact label key (e.g., rmh200solidv3) -> vaf
    - base_map: latest per panel_base (RMH200Solid/Haemonc) -> vaf
    """
    rows = db.execute(
        text(
            """
            SELECT panel_base, name, version, vaf, updated_at, id
            FROM mdx.vpanels
            WHERE panel_base IN ('RMH200Solid', 'Haemonc')
            ORDER BY panel_base, version DESC NULLS LAST, updated_at DESC, id DESC
            """
        )
    ).mappings().all()
    label_map: dict[str, float] = {}
    base_map: dict[str, float] = {}
    for r in rows:
        base = (r.get("panel_base") or "").strip()
        if not base:
            continue
        try:
            vaf = float(r.get("vaf"))
        except Exception:
            continue
        name = (r.get("name") or "").strip().replace(" ", "")
        ver = (r.get("version") or "").strip()
        if name and ver:
            label_map[f"{name}v{ver}".lower()] = vaf
        elif name:
            label_map[name.lower()] = vaf
        # Ordered query gives latest first per base.
        if base not in base_map:
            base_map[base] = vaf
    return label_map, base_map


def _panel_label_key(raw: str | None) -> str | None:
    ref = resolve_vpanel_reference(raw)
    if not ref:
        return None
    name = (ref.name or "").strip().replace(" ", "")
    ver = (ref.version or "").strip()
    if not name:
        return None
    return f"{name}v{ver}".lower() if ver else name.lower()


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


def _import_pool_for_external(
    pool_id: int,
    pool_code: str,
    user_id: Optional[int],
    *,
    action_prefix: str,
    pipeline_value: str,
) -> ImportResult:
    """Main entry: import a completed pool to external Reporter.

    Behavior:
    - Loads run and sample details from DB.
    - In dry-run: writes JSON payload to file and audits; no POST.
    - In live mode: performs POST /add_new_run, updates per-sample last-import fields, audits summary.
    """
    settings = get_settings()
    reports_root = Path(settings.report_formatter_root.rstrip("/")) / "001.reports" / pool_code / "imports"
    reports_root.mkdir(parents=True, exist_ok=True)

    with SessionLocal() as db:
        is_somatic_import = action_prefix == "somatic"
        is_germline_import = action_prefix == "germline"
        server_dry_run = bool(getattr(settings, "external_api_call_with_dry_run", False))
        # Load run (most recent for this pool)
        run = db.execute(
            text(
                "SELECT id, run_name, set_up_date FROM mdx.runs WHERE pool_id=:pid ORDER BY set_up_date DESC NULLS LAST, id DESC LIMIT 1"
            ),
            {"pid": pool_id},
        ).mappings().first()
        if not run:
            # Audit and bail
            det = json.dumps({"action": f"{action_prefix}_import", "ok": False, "reason": "no_run_for_pool"})
            db.execute(
                text("INSERT INTO mdx.audit_logs (user_id, entity_type, entity_id, action, details) VALUES (:uid, 'pool', :pid, :act, CAST(:det AS jsonb))"),
                {"uid": user_id, "pid": pool_id, "act": f"{action_prefix}_import_error", "det": det},
            )
            db.commit()
            return ImportResult(ok=False, pool_code=pool_code, run_name="", error="No run found for pool")

        run_name = run.get("run_name") or pool_code
        set_up_date = _iso_date(run.get("set_up_date"))

        # Load samples with vpanel and target_bed info
        rows = db.execute(
            text(
                """
                SELECT s.id, s.molecular_sample_id, s.ngs_sample_name, s.sample_name_t, s.sample_name_n,
                       s.tumour_type, s.tumour_content, s.coverage, s.min_freq, s.min_alt, s.amp, s.del,
                       s.target_bed,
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

        token: Optional[str] = None
        try:
            token = _login(
                settings.external_api_base_url,
                settings.external_api_username,
                settings.external_api_password,
                settings.external_api_timeout_seconds,
            )
        except Exception:
            token = None

        # Build request body for add_new_run
        body_samples: List[Dict[str, Any]] = []
        samples_with_vpanel = 0
        plan_samples: List[Dict[str, Any]] = []
        panel_label_vaf_map, panel_base_vaf_map = _panel_vaf_maps(db)
        for r in rows:
            sid = _choose_sample_id(r)
            vlabel = _vpanel_label(r)
            vlabel = _normalize_external_import_vpanel(vlabel)
            target_bed = (r.get("target_bed") or "").strip()
            panel_base = canonical_target_bed_base(target_bed)
            # Somatic-only normalization rule requested by operations:
            # - Normalize target_bed independently from the target_bed value.
            # - Normalize vpanel only when the original vpanel itself indicates
            #   RMH200Solid/Haemonc.
            forced_bed = None
            if is_somatic_import:
                forced_bed = _somatic_panel_v3(target_bed)
                if forced_bed:
                    target_bed = forced_bed
                forced_vpanel = _somatic_panel_v3(vlabel)
                if forced_vpanel:
                    vlabel = forced_vpanel
                elif forced_bed and not vlabel:
                    # No explicit vpanel selected; align vpanel token with normalized target_bed.
                    vlabel = forced_bed
            if is_germline_import:
                target_bed, vlabel = _normalize_germline_galeas_vpanel(target_bed, vlabel)
            if not vlabel and target_bed:
                # Fallback label for rows with empty samples.vpanel.
                vlabel = (target_bed or "").replace(" ", "")
            # Server contract quirk: RMH200SolidHRD does not accept a v1.0 suffix.
            vlabel = _normalize_rmh200solidhrd_vpanel(vlabel or "")
            if vlabel:
                samples_with_vpanel += 1
            plan_samples.append(
                {
                    "sample": sid,
                    "ngs_sample_name": r.get("ngs_sample_name") or sid,
                    "vpanel": vlabel or None,
                    "target_bed": target_bed or None,
                }
            )
            resolved_panel_vaf = None
            for raw_lbl in (r.get("vpanel_text"), target_bed):
                key = _panel_label_key(raw_lbl)
                if key and key in panel_label_vaf_map:
                    resolved_panel_vaf = panel_label_vaf_map[key]
                    break
            if resolved_panel_vaf is None and panel_base and panel_base in panel_base_vaf_map:
                resolved_panel_vaf = panel_base_vaf_map[panel_base]

            min_freq_val = None
            # For RMH200Solid/Haemonc rows without explicit vpanel_id, prefer panel VAF
            # resolved from sample's label/target_bed metadata.
            if (r.get("vpanel_id") is None) and (panel_base in ("RMH200Solid", "Haemonc")) and (resolved_panel_vaf is not None):
                min_freq_val = resolved_panel_vaf
            try:
                if min_freq_val is None and r.get("min_freq") is not None:
                    min_freq_val = float(r.get("min_freq"))
            except Exception:
                min_freq_val = None
            if min_freq_val is None and resolved_panel_vaf is not None:
                min_freq_val = resolved_panel_vaf
            item: Dict[str, Any] = {
                "molecular_sample_id": format_mcodes_lookup_sample_id(sid),
                "ngs_sample_name": r.get("ngs_sample_name") or sid,
                "sample_name_t": r.get("sample_name_t") or r.get("ngs_sample_name") or sid,
                "sample_name_n": r.get("sample_name_n") or r.get("ngs_sample_name") or sid,
                "tumour_type": (r.get("tumour_type") or "0|any"),
                "tumour_content": float(r.get("tumour_content") or 0.5),
                "coverage": float(r.get("coverage") or 0.85),
                "min_freq": float(min_freq_val if min_freq_val is not None else 0.01),
                "min_alt": int(r.get("min_alt") or 5),
                "CNV_threshold": 2,
                "target_bed": target_bed or None,
                "vpanel": vlabel or None,
            }
            # Always include CNV amplitude/deletion with defaults if DB values are missing
            amp_val = r.get("amp")
            del_val = r.get("del")
            item["amp"] = (float(amp_val) if amp_val is not None else 2.5)
            item["del"] = (float(del_val) if del_val is not None else 0.5)
            body_samples.append(item)

        req_body = {
            "run_name": run_name,
            "set_up_date": set_up_date,
            "ngs_pool_id": pool_code,
            "pipeline": pipeline_value,
            "panel_id": settings.external_panel_id,
            "analysed": settings.external_analysed_value,
            # Default genome build for all external imports.
            # Keep explicit in payload so downstream API behavior is deterministic.
            "genomes": "GRCh38",
            "samples": body_samples,
        }

        # Write audit start + per-sample plan
        start_det = json.dumps({
            "action": f"{action_prefix}_import_start",
            "pool_code": pool_code,
            "run_name": run_name,
            "samples": len(body_samples),
            "dry_run": bool(settings.external_api_dry_run),
        })
        db.execute(
            text("INSERT INTO mdx.audit_logs (user_id, entity_type, entity_id, action, details) VALUES (:uid, 'pool', :pid, :act, CAST(:det AS jsonb))"),
            {"uid": user_id, "pid": pool_id, "act": f"{action_prefix}_import_start", "det": start_det},
        )
        # Keep plan audit compact; full per-sample detail is emitted only on failures.
        plan_det = json.dumps({
            "action": f"{action_prefix}_import_plan",
            "pool_code": pool_code,
            "run_name": run_name,
            "samples_total": len(plan_samples),
            "samples_with_vpanel": samples_with_vpanel,
        })
        db.execute(
            text("INSERT INTO mdx.audit_logs (entity_type, entity_id, action, details) VALUES ('pool', :pid, :act, CAST(:det AS jsonb))"),
            {"pid": pool_id, "act": f"{action_prefix}_import_plan", "det": plan_det},
        )
        db.commit()

        ts = __import__("datetime").datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%SZ")
        out_fp = reports_root / f"{run_name}__add_new_run__{ts}.json"
        # Always write request JSON (even in live mode or on failures)
        try:
            with out_fp.open("w", encoding="utf-8") as fh:
                json.dump(req_body, fh, indent=2, ensure_ascii=False)
        except Exception:
            # Non-fatal: proceed without blocking external submission
            pass

        # Dry-run: write JSON to file and audit
        if settings.external_api_dry_run and not server_dry_run:
            det = json.dumps({
                "action": f"{action_prefix}_import_dry_run",
                "pool_code": pool_code,
                "run_name": run_name,
                "file_path": str(out_fp),
                "samples": len(body_samples),
                "samples_with_vpanel": samples_with_vpanel,
            })
            db.execute(
                text("INSERT INTO mdx.audit_logs (entity_type, entity_id, action, details) VALUES ('pool', :pid, :act, CAST(:det AS jsonb))"),
                {"pid": pool_id, "act": f"{action_prefix}_import_dry_run", "det": det},
            )
            db.commit()
            return ImportResult(
                ok=True,
                pool_code=pool_code,
                run_name=run_name,
                file_path=str(out_fp),
                samples_total=len(body_samples),
                samples_with_vpanel=samples_with_vpanel,
            )

        # Live mode: POST add_new_run
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        url = settings.external_api_base_url.rstrip("/") + "/add_new_run"
        resp = requests.post(
            url,
            headers=headers,
            json=req_body,
            params={"dry_run": "true" if server_dry_run else "false"},
            timeout=settings.external_api_timeout_seconds,
        )
        # External API contract:
        # - 200 => dry_run validated and rolled back
        # - 201 => committed
        accepted_statuses = {200} if server_dry_run else {200, 201}
        ok = resp.status_code in accepted_statuses
        mode = "dry_run" if resp.status_code == 200 else ("committed" if resp.status_code == 201 else "unexpected_status")
        external_run_id: Optional[str] = None
        external_sample_ids: Optional[list[Any]] = None
        external_sample_panel_pair_ids: Optional[list[Any]] = None
        try:
            rj = resp.json() if resp.content else {}
            external_run_id = str(rj.get("id")) if isinstance(rj, dict) and rj.get("id") is not None else None
            if isinstance(rj, dict):
                # These fields are present on commit responses in the new API contract.
                sids = rj.get("sample_ids")
                spp = rj.get("sample_panel_pair_ids")
                external_sample_ids = sids if isinstance(sids, list) else None
                external_sample_panel_pair_ids = spp if isinstance(spp, list) else None
        except Exception:
            rj = {"text": (resp.text or "")[-2000:]}

        # Update last import fields per-sample and set status (best-effort; schema may not have columns yet)
        try:
            if ok:
                for r in rows:
                    db.execute(
                        text(
                            "UPDATE mdx.samples SET last_import_trial_id = :tid, last_imported_at = NOW(), last_import_status = :st, last_import_external_run_id = :rid, status = 'imported'::sample_status WHERE id = :sid"
                        ),
                        {"tid": None, "st": "ok", "rid": external_run_id, "sid": int(r.get("id"))},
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
            "action": f"{action_prefix}_import_submit",
            "pool_code": pool_code,
            "run_name": run_name,
            "ok": ok,
            "status": resp.status_code,
            "status_mode": mode,
            "accepted_statuses": sorted(accepted_statuses),
            "request_dry_run": server_dry_run,
            "external_run_id": external_run_id,
            "sample_ids": external_sample_ids,
            "sample_panel_pair_ids": external_sample_panel_pair_ids,
            "samples_total": len(body_samples),
            "response": (rj if isinstance(rj, dict) else {"body": rj})
        })
        db.execute(
            text("INSERT INTO mdx.audit_logs (entity_type, entity_id, action, details) VALUES ('pool', :pid, :act, CAST(:det AS jsonb))"),
            {"pid": pool_id, "act": f"{action_prefix}_import_summary", "det": det},
        )
        db.commit()

        # Per-sample result echo (mirrors plan; external API does not return per-sample statuses)
        try:
            res_obj: Dict[str, Any] = {
                "action": f"{action_prefix}_import_result",
                "pool_code": pool_code,
                "run_name": run_name,
                "ok": ok,
                "samples_total": len(body_samples),
            }
            # Emit bulky per-sample payload only when import fails.
            if not ok:
                res_obj["samples"] = plan_samples
            res_det = json.dumps(res_obj)
            db.execute(
                text("INSERT INTO mdx.audit_logs (entity_type, entity_id, action, details) VALUES ('pool', :pid, :act, CAST(:det AS jsonb))"),
                {"pid": pool_id, "act": f"{action_prefix}_import_result", "det": res_det},
            )
            db.commit()
        except Exception:
            db.rollback()

        return ImportResult(
            ok=ok,
            pool_code=pool_code,
            run_name=run_name,
            external_run_id=external_run_id,
            samples_total=len(body_samples),
            samples_with_vpanel=samples_with_vpanel,
            error=None if ok else f"HTTP {resp.status_code}",
        )


def import_germline_for_pool(pool_id: int, pool_code: str, user_id: Optional[int]) -> ImportResult:
    """Import a completed germline pool to external Reporter."""
    settings = get_settings()
    return _import_pool_for_external(
        pool_id,
        pool_code,
        user_id,
        action_prefix="germline",
        pipeline_value=settings.germline_import_pipeline_value,
    )


def import_somatic_for_pool(pool_id: int, pool_code: str, user_id: Optional[int]) -> ImportResult:
    """Import a completed somatic pool to external Reporter."""
    settings = get_settings()
    return _import_pool_for_external(
        pool_id,
        pool_code,
        user_id,
        action_prefix="somatic",
        pipeline_value=settings.somatic_import_pipeline_value,
    )


def import_cfdna_for_pool(pool_id: int, pool_code: str, user_id: Optional[int]) -> ImportResult:
    """Import a completed cfDNA pool to external Reporter."""
    settings = get_settings()
    return _import_pool_for_external(
        pool_id,
        pool_code,
        user_id,
        action_prefix="cfdna",
        pipeline_value=settings.cfdna_import_pipeline_value,
    )


def import_mixed_for_pool(pool_id: int, pool_code: str, user_id: Optional[int]) -> ImportResult:
    """Import a completed Mixed pool to external Reporter."""
    settings = get_settings()
    return _import_pool_for_external(
        pool_id,
        pool_code,
        user_id,
        action_prefix="mixed",
        pipeline_value=settings.mixed_import_pipeline_value,
    )
