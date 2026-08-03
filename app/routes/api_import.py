from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException, status
from pydantic import BaseModel
from typing import Any, Dict, List, Optional
from pathlib import Path
import json

from sqlalchemy import text
from sqlalchemy.orm import Session

from ..db import get_db
from ..config import get_settings
from ..security.api_key import require_api_key
from ..services.sample_classification import is_technical_sample
from ..services.run_parameters import parse_reagent_kit_from_run_parameters
from ..services.samplesheet_hygiene import (
    find_embedded_newline_columns,
    sanitize_metadata_value,
)
from ..vpanel_labels import (
    canonical_target_bed_base,
    is_somatic_wgs_override_row,
    resolve_vpanel_reference,
    version_lookup_candidates,
)
from .api_multiqc import (
    json_dumps,
    _extract_import_info,
    _discover_sample_ids,
    _extract_and_upsert_metrics,
)


router = APIRouter(prefix="/api/import", tags=["import"])


class PoolImportRequest(BaseModel):
    pool_code: str
    import_multiqc: bool = True
    import_coverage: bool = True
    advance_status: bool = True


def _status_update_error_payload(e: Exception) -> dict:
    """Return rich, JSON-safe exception details for status-update failures."""
    payload = {
        "ok": False,
        "error": str(e),
        "error_repr": repr(e),
        "error_type": type(e).__name__,
    }
    detail = getattr(e, "detail", None)
    if detail is not None:
        payload["error_detail"] = detail
    return payload


def _require_api_key(x_api_key: Optional[str]) -> None:
    require_api_key(x_api_key)


def _to_num(val: Any) -> Any:
    """Best-effort numeric coercion for QC coverage values.

    Teaching note:
    - Upstream CSVs may contain placeholders like 'NA', empty strings, or percentages.
    - We coerce invalid/non-finite values to None so NUMERIC inserts become SQL NULL
      instead of failing the whole pool import transaction.
    """
    try:
        if isinstance(val, str):
            v = val.strip().replace("%", "")
            if v == "":
                return None
            if v.lower() in ("na", "nan", "inf", "infinity", "+inf", "+infinity", "-inf", "-infinity"):
                return None
            if any(ch in v for ch in (".", "e", "E")):
                return float(v)
            return int(v)
        if isinstance(val, (int, float)):
            import math
            return val if (isinstance(val, int) or math.isfinite(val)) else None
    except Exception:
        return None
    return None


def _to_float_or_none(val: Any) -> float | None:
    if val is None:
        return None
    try:
        f = float(val)
        import math
        return f if math.isfinite(f) else None
    except Exception:
        return None


def _parse_cov_csv(path: Path) -> Optional[Dict[str, Any]]:
    import csv
    sample_name = path.name.split(".")[0]
    aligned_bases_pct = None
    avg_alignment_cov = None
    aligned_reads_pct = None
    try:
        with path.open("r", newline="") as fh:
            reader = csv.reader(fh)
            for row in reader:
                if not row or len(row) < 3:
                    continue
                if (row[0] or "").strip() != "COVERAGE SUMMARY":
                    continue
                metric = (row[2] or "").strip()
                val = (row[3] if len(row) > 3 else None)
                pct = (row[4] if len(row) > 4 else None)
                if metric == "Aligned bases in QC coverage region":
                    aligned_bases_pct = pct
                elif metric == "Average alignment coverage over QC coverage region":
                    avg_alignment_cov = val
                elif metric == "Aligned reads in QC coverage region":
                    aligned_reads_pct = pct
    except Exception:
        return None
    if aligned_bases_pct is None and avg_alignment_cov is None and aligned_reads_pct is None:
        return None
    return {
        "sample_name": sample_name,
        "aligned_bases_pct": _to_num(aligned_bases_pct),
        "avg_alignment_cov": _to_num(avg_alignment_cov),
        "aligned_reads_pct": _to_num(aligned_reads_pct),
    }


@router.post("/pool")
def import_pool(
    req: PoolImportRequest,
    db: Session = Depends(get_db),
    x_api_key: Optional[str] = Header(None),
):
    _require_api_key(x_api_key)
    settings = get_settings()
    # Normalize Pool_ID casing to canonical 'Pool_' prefix
    import re as _re_pc
    pool = req.pool_code
    if pool:
        pool = (pool or "").strip()
        if _re_pc.match(r"(?i)^pool_", pool):
            pool = "Pool_" + pool[5:]
    results: Dict[str, Any] = {"pool": pool}
    # Resolve pool_id for audit context if present
    pool_id_row = db.execute(text("SELECT id FROM mdx.pools WHERE pool_code=:c"), {"c": pool}).mappings().first()
    pool_id: Optional[int] = int(pool_id_row["id"]) if pool_id_row else None

    # MultiQC import
    if req.import_multiqc:
        # Strict reports-root layout: <REPORTS_ROOT>/001.reports/<Pool>/Stats/MultiQC/<Pool>.multiqc.report_data/multiqc_data.json
        reports_root = Path(get_settings().report_formatter_root.rstrip("/")) / "001.reports"
        mqc_path = reports_root / pool / "Stats" / "MultiQC" / f"{pool}.multiqc.report_data" / "multiqc_data.json"
        if mqc_path.exists():
            try:
                doc = json.loads(mqc_path.read_text())
                import_info = _extract_import_info(doc)
                imp = db.execute(
                    text(
                        """
                        INSERT INTO mdx.mqc_imports (source_name, source_hash, multiqc_version, notes)
                        VALUES (:name, :hash, :ver, :notes)
                        RETURNING id
                        """
                    ),
                    import_info,
                ).scalar_one()
                db.execute(
                    text("INSERT INTO mdx.mqc_multiqc_data (import_id, data) VALUES (:imp, CAST(:data AS jsonb))"),
                    {"imp": imp, "data": json_dumps(doc)},
                )
                # mapping
                names = _discover_sample_ids(doc)
                matched = 0
                for name in sorted(names):
                    row = db.execute(text("SELECT id FROM mdx.samples WHERE ngs_sample_name=:n"), {"n": name}).mappings().first()
                    ok = bool(row)
                    db.execute(
                        text(
                            """
                            INSERT INTO mdx.mqc_sample_map (import_id, external_sample_name, sample_id, matched)
                            VALUES (:imp, :name, :sid, :matched)
                            ON CONFLICT (import_id, external_sample_name) DO UPDATE SET sample_id = EXCLUDED.sample_id, matched = EXCLUDED.matched
                            """
                        ),
                        {"imp": imp, "name": name, "sid": (row["id"] if row else None), "matched": ok},
                    )
                    if ok:
                        matched += 1
                # derived metrics
                _extract_and_upsert_metrics(db, imp)
                results["multiqc"] = {"import_id": imp, "samples_seen": len(names), "samples_matched": matched}
            except Exception as e:
                # Best-effort audit for failure (requires pool context)
                if pool_id is None:
                    pid_row = db.execute(text("SELECT id FROM mdx.pools WHERE pool_code=:c"), {"c": pool}).mappings().first()
                    pool_id_local = int(pid_row["id"]) if pid_row else None
                else:
                    pool_id_local = pool_id
                if pool_id_local is not None:
                    det = json_dumps({"ok": False, "pool_code": pool, "stage": "multiqc", "error": str(e)})
                    try:
                        db.execute(
                            text("INSERT INTO mdx.audit_logs (user_id, entity_type, entity_id, action, details) VALUES (NULL, 'pool', :pid, 'pool_qc_import', CAST(:det AS jsonb))"),
                            {"pid": pool_id_local, "det": det},
                        )
                        db.commit()
                    except Exception:
                        db.rollback()
                raise HTTPException(status_code=400, detail=f"MultiQC import failed: {e}")
        else:
            results["multiqc"] = {"skipped": True, "reason": f"Not found: {mqc_path}"}

    # Coverage import
    if req.import_coverage:
        # Strict reports-root Stats directory: <REPORTS_ROOT>/001.reports/<Pool>/Stats/*.csv
        reports_root = Path(get_settings().report_formatter_root.rstrip("/")) / "001.reports"
        cov_dir = reports_root / pool / "Stats"
        if cov_dir.exists():
            rows: List[Dict[str, Any]] = []
            for fp in cov_dir.glob("*.csv"):
                parsed = _parse_cov_csv(fp)
                if parsed:
                    rows.append(parsed)
            inserted = 0
            for r in rows:
                name = r.get("sample_name")
                row = db.execute(text("SELECT id, run_id FROM mdx.samples WHERE ngs_sample_name=:n"), {"n": name}).mappings().first()
                if not row:
                    continue
                db.execute(
                    text(
                        """
                        INSERT INTO mdx.qc_coverage_metrics (sample_id, run_id, aligned_bases_pct, avg_alignment_cov, aligned_reads_pct)
                        VALUES (:sid, :rid, :ab, :avg, :ar)
                        """
                    ),
                    {
                        "sid": row["id"],
                        "rid": row["run_id"],
                        "ab": r.get("aligned_bases_pct"),
                        "avg": r.get("avg_alignment_cov"),
                        "ar": r.get("aligned_reads_pct"),
                    },
                )
                inserted += 1
            results["coverage"] = {"rows": len(rows), "inserted": inserted}
        else:
            results["coverage"] = {"skipped": True, "reason": f"Not found: {cov_dir}"}

    # Optionally advance status to 'completed' after QC imports
    status_update = None
    if req.advance_status and (req.import_multiqc or req.import_coverage):
        try:
            from .api_pools import update_pool_status, PoolStatusUpdate
            status_update = update_pool_status(
                req.pool_code,
                PoolStatusUpdate(status="completed", reason="multiqc/coverage imported"),
                db=db,
                x_api_key=x_api_key,
            )
        except Exception as e:
            status_update = _status_update_error_payload(e)

    # Success audit: summarize QC imports for the pool
    try:
        if pool_id is None:
            pid_row = db.execute(text("SELECT id FROM mdx.pools WHERE pool_code=:c"), {"c": pool}).mappings().first()
            pool_id = int(pid_row["id"]) if pid_row else None
        if pool_id is not None:
            det = json_dumps({"ok": True, "pool_code": pool, **results, "status_update": status_update})
            db.execute(
                text("INSERT INTO mdx.audit_logs (user_id, entity_type, entity_id, action, details) VALUES (NULL, 'pool', :pid, 'pool_qc_import', CAST(:det AS jsonb))"),
                {"pid": pool_id, "det": det},
            )
    except Exception:
        # Do not block on audit failure
        pass

    db.commit()
    return {"ok": True, **results, "status_update": status_update}


class SamplesheetImportRequest(BaseModel):
    file: str  # Absolute path or path relative to SAMPLESHEETS_ROOT
    pool_code: Optional[str] = None
    pool_name: Optional[str] = None
    pipeline: str = "demo"


def _parse_samplesheet_csv(path: Path) -> list[dict]:
    import csv, re
    rows: list[dict] = []
    # Normalize known header variants to canonical keys
    def norm_key(k: str) -> str:
        k0 = (k or "").strip().lower()
        k0 = re.sub(r"\s+", " ", k0)
        k0 = k0.replace(" ", "_")
        mapping = {
            "run": "run_id",
            "runid": "run_id",
            "run_name": "run_id",
            "run_id": "run_id",
            "pool": "pool_id",
            "proj": "proj_id",
            "project": "proj_id",
            "project_id": "proj_id",
            "samp_id": "samp_id",
            "sample_id": "samp_id",
            "sampname": "samp_name",
            "samp_name": "samp_name",
            "sample_name": "samp_name",
            "tumour_content": "tumour_content",
            "tumor_content": "tumour_content",
            "tumour_type": "tumour_type",
            "tumor_type": "tumour_type",
            "vpanel": "vpanel",
        }
        return mapping.get(k0, k0)

    with path.open("r", newline="", encoding="utf-8-sig") as fh:
        class NoComment:
            def __init__(self, f):
                self.f = f
            def __iter__(self):
                for line in self.f:
                    s = line.lstrip()
                    # Ignore comment/metadata lines at the top (starting with '#') and blank lines
                    if not s or s.startswith("#"):
                        continue
                    yield line
        rdr = csv.DictReader(NoComment(fh))
        for r in rdr:
            nr: dict[str, str] = {}
            orig_map: Dict[str, str] = {}
            for k, v in r.items():
                nk = norm_key(k)
                nr[nk] = v
                if nk not in orig_map:
                    orig_map[nk] = k
            nr["__orig_headers"] = orig_map
            rows.append(nr)
    return rows


@router.post("/samplesheet")
def import_samplesheet(
    req: SamplesheetImportRequest,
    db: Session = Depends(get_db),
    x_api_key: Optional[str] = Header(None),
):
    """Import a samplesheet CSV from the server's samplesheets root.

    Behavior mirrors scripts.import_samplesheet: creates/uses the pool, creates runs
    and inserts samples if not already present.
    """
    _require_api_key(x_api_key)
    settings = get_settings()
    fp = Path(req.file)
    if not fp.is_absolute():
        fp = Path(settings.samplesheets_root) / req.file
    if not fp.exists():
        raise HTTPException(status_code=404, detail=f"Samplesheet not found: {fp}")

    rows = _parse_samplesheet_csv(fp)
    if not rows:
        raise HTTPException(status_code=400, detail="Samplesheet is empty or unreadable")
    newline_errors: list[str] = []
    for line_no, row in enumerate(rows, start=2):
        newline_cols = find_embedded_newline_columns(row)
        if newline_cols:
            newline_errors.append(
                f"Line {line_no}: embedded line break detected in column(s): "
                f"{', '.join(newline_cols)}"
            )
    if newline_errors:
        raise HTTPException(
            status_code=400,
            detail=(
                "Samplesheet contains embedded line breaks inside cell values. "
                + " ".join(newline_errors)
            ),
        )

    # Resolve pool code (normalize to canonical 'Pool_' prefix casing)
    pc = req.pool_code or rows[0].get("pool_id") or rows[0].get("proj_id")
    import re as _re_pc
    if pc:
        pc = (pc or "").strip()
        if _re_pc.match(r"(?i)^pool_", pc):
            pc = "Pool_" + pc[5:]
    pool_code = pc
    if not pool_code:
        raise HTTPException(status_code=400, detail="Unable to determine pool code; pass pool_code or include pool_id/proj_id in CSV")

    # Determine runs in the file
    run_names = sorted({r.get("run_id") for r in rows if r.get("run_id")})
    if not run_names:
        # Help the user by listing detected columns
        cols = sorted({k for r in rows for k in r.keys()})
        raise HTTPException(status_code=400, detail=f"No run_id values found in samplesheet; columns seen: {cols}")

    # If pool exists, only allow when RUN_FOLDER_ID is blank (pre-generated pool)
    prow = db.execute(text("SELECT id, run_folder_id FROM mdx.pools WHERE pool_code=:c"), {"c": pool_code}).mappings().first()
    if prow is not None:
        rf = prow.get("run_folder_id")
        rf = (rf or "").strip() if isinstance(rf, str) else rf
        has_run = (rf is not None) and (rf != "")
        if has_run:
            raise HTTPException(status_code=409, detail=f"Pool '{pool_code}' already has a RUN_FOLDER_ID ('{rf}'); refusing duplicate import")

    # Upserts
    pool_id = db.execute(
        text("INSERT INTO pools (pool_code, name) VALUES (:c, :n) ON CONFLICT (pool_code) DO NOTHING RETURNING id"),
        {"c": pool_code, "n": req.pool_name or pool_code},
    ).scalar()
    if pool_id is None:
        pool_id = db.execute(text("SELECT id FROM pools WHERE pool_code=:c"), {"c": pool_code}).scalar_one()
    # Ensure name is set for pre-generated pools (match pool_code) if absent
    db.execute(
        text("UPDATE mdx.pools SET name=pool_code WHERE id=:pid AND (name IS NULL OR name='')"),
        {"pid": int(pool_id)},
    )
    # Set initial status to 'sequencing' when samplesheet is imported
    db.execute(text("UPDATE pools SET status = 'sequencing'::mdx.pool_status WHERE id=:pid"), {"pid": pool_id})

    # Panels
    panels: dict[str, int] = {}
    distinct_panels = sorted({r.get("vpanel") for r in rows if r.get("vpanel")})
    for vp in distinct_panels:
        pid = db.execute(
            text("INSERT INTO panels (ngs_panel, name) VALUES (:p,:p) ON CONFLICT (ngs_panel) DO NOTHING RETURNING id"),
            {"p": vp},
        ).scalar()
        if pid is None:
            pid = db.execute(text("SELECT id FROM panels WHERE ngs_panel=:p"), {"p": vp}).scalar_one()
        panels[vp] = int(pid)

    # Runs
    run_ids: dict[str, int] = {}
    for rn in run_names:
        rrows = [r for r in rows if r.get("run_id") == rn]
        sub_panels = sorted({r.get("vpanel") for r in rrows if r.get("vpanel")})
        panel_id = None
        if len(sub_panels) == 1:
            panel_id = panels.get(sub_panels[0])
        rid = db.execute(
            text(
                """
                INSERT INTO runs (run_name, set_up_date, pool_id, pipeline, panel_id, analysed)
                VALUES (:r, NOW(), :pool, :pipe, :panel, TRUE)
                ON CONFLICT (run_name) DO NOTHING
                RETURNING id
                """
            ),
            {"r": rn, "pool": pool_id, "pipe": req.pipeline, "panel": panel_id},
        ).scalar()
        if rid is None:
            rid = db.execute(text("SELECT id FROM runs WHERE run_name=:r"), {"r": rn}).scalar_one()
        run_ids[rn] = int(rid)
        # Ensure run is associated to this pool even if it existed already
        db.execute(
            text("UPDATE runs SET pool_id=:p WHERE run_name=:r AND (pool_id IS DISTINCT FROM :p)"),
            {"p": pool_id, "r": rn},
        )
        # Denormalized: record the canonical run folder ID on the pool
        db.execute(
            text("UPDATE pools SET run_folder_id=:rf WHERE id=:pid AND (run_folder_id IS DISTINCT FROM :rf)"),
            {"rf": rn, "pid": pool_id},
        )

    # Samples
    inserted = 0
    for r in rows:
        rn = r.get("run_id")
        rid = run_ids.get(rn)
        if not rid:
            continue
        msid = r.get("samp_id")
        ngs = r.get("samp_name") or msid
        vpanel_raw = (r.get("vpanel") or "").strip()
        # Classify technical samples with explicit primary/secondary ids so
        # 25S/26S rules apply only to the secondary (display/NGS) identifier.
        is_external = is_technical_sample(
            primary_sample_id=msid,
            secondary_sample_id=ngs,
            vpanel=vpanel_raw,
        )
        tumour_type = r.get("tumour_type") or None
        tc = None
        try:
            tc_raw = r.get("tumour_content")
            tc = float(tc_raw) if tc_raw not in (None, "") else None
        except Exception:
            tc = None

        exists = db.execute(
            text("SELECT 1 FROM samples WHERE run_id=:run AND ngs_sample_name=:ngs LIMIT 1"),
            {"run": rid, "ngs": ngs},
        ).first()
        if exists:
            continue

        # Build metadata: capture all fields not mapped to typed columns; include empty values
        used_keys = {
            "run_id","pool_id","proj_id","samp_id","samp_name","tumour_type","tumour_content","vpanel","target_bed"
        }
        md: Dict[str, Dict[str, str]] = {}
        orig_map = r.get("__orig_headers") or {}
        for k, v in r.items():
            if k == "__orig_headers" or k in used_keys:
                continue
            md[k] = {
                "value": sanitize_metadata_value(v),
                "source": orig_map.get(k, k),
                "source_norm": k,
            }

        # Resolve virtual panel VAF using target_bed panel context so legacy
        # samplesheet imports stay aligned with mdx.vpanels thresholds.
        is_wgs_override = is_somatic_wgs_override_row(r.get("seq_type"), r.get("target_bed"), r.get("vpanel"))
        vpanel_vaf_val = None
        vpanel_id_val = None
        if vpanel_raw and not is_wgs_override:
            ref = resolve_vpanel_reference(vpanel_raw)
            base = (ref.name if ref else vpanel_raw).strip()
            ver = (ref.version if ref else None)
            target_panel_base = canonical_target_bed_base(r.get("target_bed"))
            params = {"n": base, "panel_base": target_panel_base}
            if ver:
                row_vp = None
                for vv in version_lookup_candidates(ver):
                    row_vp = db.execute(
                        text(
                            """
                            SELECT id, vaf
                            FROM mdx.vpanels
                            WHERE LOWER(name)=LOWER(:n)
                              AND version=:v
                              AND (CAST(:panel_base AS text) IS NULL OR LOWER(panel_base) = LOWER(CAST(:panel_base AS text)))
                            ORDER BY updated_at DESC
                            LIMIT 1
                            """
                        ),
                        {**params, "v": vv},
                    ).mappings().first()
                    if row_vp:
                        break
            else:
                row_vp = db.execute(
                    text(
                        """
                        SELECT id, vaf
                        FROM mdx.vpanels
                        WHERE LOWER(name)=LOWER(:n)
                          AND (CAST(:panel_base AS text) IS NULL OR LOWER(panel_base) = LOWER(CAST(:panel_base AS text)))
                        ORDER BY version DESC, updated_at DESC
                        LIMIT 1
                        """
                    ),
                    params,
                ).mappings().first()
            if row_vp:
                vpanel_id_val = row_vp.get("id")
                vpanel_vaf_val = row_vp.get("vaf")

        # Prefer virtual panel VAF when available so sample thresholds stay in
        # sync with panel definitions; fall back to CSV if vpanel could not be
        # resolved.
        desired_min_freq = None
        mf_csv = r.get("min_freq")
        try:
            if vpanel_vaf_val is not None:
                desired_min_freq = float(vpanel_vaf_val)
            elif mf_csv is not None and str(mf_csv).strip() != "":
                desired_min_freq = float(mf_csv)
        except Exception:
            desired_min_freq = None
        if is_wgs_override:
            md["workflow_override"] = "WGS"

        db.execute(
            text(
                """
                INSERT INTO samples (
                  run_id, pool_id, molecular_sample_id, ngs_sample_name, sample_name_t,
                  tumour_type, tumour_content, min_freq, external, status, analysed, vpanel, vpanel_id, target_bed, metadata
                ) VALUES (:run, :pool, :msid, :ngs, :ngs, :tt, :tc, :min_freq, :external, 'processing', TRUE, :vpanel, :vpanel_id, :tbed, CAST(:metadata AS jsonb))
                """
            ),
            {
                "run": rid,
                "pool": pool_id,
                "msid": msid,
                "ngs": ngs,
                "tt": tumour_type,
                "tc": tc,
                "min_freq": desired_min_freq,
                "external": is_external,
                "vpanel": vpanel_raw or None,
                "vpanel_id": int(vpanel_id_val) if vpanel_id_val else None,
                "tbed": r.get("target_bed") or None,
                "metadata": json.dumps(md),
            },
        )
        inserted += 1

    db.commit()
    return {"ok": True, "pool": pool_code, "runs": len(run_names), "inserted_samples": inserted}


class InteropImportRequest(BaseModel):
    run_folder: str  # Folder name under INTEROP_ROOT (or absolute path)
    pool_code: Optional[str] = None
    advance_status: bool = True


@router.post("/interop")
def import_interop(
    req: InteropImportRequest,
    db: Session = Depends(get_db),
    x_api_key: Optional[str] = Header(None),
):
    """Import InterOp run summary and per-lane metrics for a run_folder.

    Reads from the configured INTEROP_ROOT; pass an absolute path to override.
    """
    _require_api_key(x_api_key)
    from ..config import get_settings
    settings = get_settings()

    root = Path(settings.interop_root)
    run_path = Path(req.run_folder)
    if not run_path.is_absolute():
        run_path = root / req.run_folder
    if not run_path.exists():
        raise HTTPException(status_code=404, detail=f"Run folder not found: {run_path}")

    # Defer to the same extraction lib used by the CLI script (inline minimal impl)
    run_name = run_path.name
    try:
        from interop import py_interop_run_metrics, py_interop_summary
        rm = py_interop_run_metrics.run_metrics()
        rm.read(str(run_path))
        summary = py_interop_summary.run_summary()
        py_interop_run_summary = py_interop_summary  # alias for lint
        py_interop_run_summary.summarize_run_metrics(rm, summary)

        # Find/create pool and run
        pool_id = None
        if req.pool_code:
            # Normalize pool code casing to 'Pool_'
            import re as _re_pc
            _pc = (req.pool_code or "").strip()
            if _re_pc.match(r"(?i)^pool_", _pc):
                _pc = "Pool_" + _pc[5:]
            pid = db.execute(
                text("INSERT INTO mdx.pools (pool_code, name) VALUES (:c,:n) ON CONFLICT (pool_code) DO NOTHING RETURNING id"),
                {"c": _pc, "n": _pc},
            ).scalar()
            if pid is None:
                pid = db.execute(text("SELECT id FROM mdx.pools WHERE pool_code=:c"), {"c": _pc}).scalar_one()
            pool_id = int(pid)
            # Ensure name is set (match pool_code) if absent
            db.execute(text("UPDATE mdx.pools SET name=pool_code WHERE id=:pid AND (name IS NULL OR name='')"), {"pid": pool_id})
        rid = db.execute(
            text("INSERT INTO mdx.runs (run_name, pool_id, analysed) VALUES (:r, :pool, TRUE) ON CONFLICT (run_name) DO NOTHING RETURNING id"),
            {"r": run_name, "pool": pool_id},
        ).scalar()
        if rid is None:
            rid = db.execute(text("SELECT id FROM mdx.runs WHERE run_name=:r"), {"r": run_name}).scalar_one()
        if pool_id is not None:
            db.execute(text("UPDATE mdx.runs SET pool_id=:p WHERE run_name=:r AND (pool_id IS DISTINCT FROM :p)"), {"p": pool_id, "r": run_name})
            db.execute(text("UPDATE mdx.pools SET run_folder_id=:rf WHERE id=:pid AND (run_folder_id IS DISTINCT FROM :rf)"), {"rf": run_name, "pid": pool_id})
    except Exception as e:
        # Failure audit (best-effort): attach to run if present, else pool
        try:
            rid_row = db.execute(text("SELECT id FROM mdx.runs WHERE run_name=:r"), {"r": run_name}).mappings().first()
            if rid_row:
                det = json_dumps({"ok": False, "run_folder": run_name, "error": str(e)})
                db.execute(
                    text("INSERT INTO mdx.audit_logs (user_id, entity_type, entity_id, action, details) VALUES (NULL, 'run', :rid, 'interop_import', CAST(:det AS jsonb))"),
                    {"rid": int(rid_row["id"]), "det": det},
                )
                db.commit()
            elif req.pool_code:
                pid_row = db.execute(text("SELECT id FROM mdx.pools WHERE pool_code=:c"), {"c": _pc}).mappings().first()
                if pid_row:
                    det = json_dumps({"ok": False, "run_folder": run_name, "pool_code": _pc, "error": str(e)})
                    db.execute(
                        text("INSERT INTO mdx.audit_logs (user_id, entity_type, entity_id, action, details) VALUES (NULL, 'pool', :pid, 'interop_import', CAST(:det AS jsonb))"),
                        {"pid": int(pid_row["id"]), "det": det},
                    )
                    db.commit()
        except Exception:
            db.rollback()
        # Re-raise as HTTP error preserving message
        if isinstance(e, HTTPException):
            raise
        raise HTTPException(status_code=400, detail=f"InterOp import failed: {e}")

    def _call_getter(obj: Any, name: str) -> Any:
        try_names = [name, name.replace("_pct", "_percent"), name.replace("percent_", "pct_")]
        for nm in try_names:
            val = getattr(obj, nm, None)
            if callable(val):
                try:
                    return val()
                except Exception:
                    continue
        return None

    wanted = [
        "cluster_count","cluster_count_pf","error_rate","first_cycle_intensity","percent_aligned",
        "percent_gt_q30","percent_occupancy_proxy","percent_occupied","projected_yield_g",
        "reads","reads_pf","yield_g",
    ]
    extra_keys = [
        "density",
        "density_pf",
        "percent_pf",
        "tile_count",
        "phasing",
        "phasing_offset",
        "phasing_slope",
        "prephasing",
        "prephasing_offset",
        "prephasing_slope",
        "percent_occupied_lower_limit",
        "percent_occupied_upper_limit",
    ]

    def _pack(obj: Any) -> dict:
        d: dict = {}
        extras: dict = {}
        for k in wanted:
            v = _call_getter(obj, k)
            d[k] = v
        for k in extra_keys:
            v = _call_getter(obj, k)
            if v is not None:
                extras[k] = v
        # InterOp total summary often exposes Reads/Reads Pf but not % Pf.
        # Keep the UI stable by deriving PF% when the explicit metric is absent.
        if extras.get("percent_pf") is None:
            reads = _to_float_or_none(d.get("reads"))
            reads_pf = _to_float_or_none(d.get("reads_pf"))
            if reads is not None and reads_pf is not None and reads > 0:
                extras["percent_pf"] = (reads_pf / reads) * 100.0
        d["extras"] = extras
        return d

    # Total
    total = getattr(summary, "total_summary", None)
    if callable(total):
        total = total()
    s = _pack(total if total is not None else summary)
    reagent_kit = parse_reagent_kit_from_run_parameters(run_path / "RunParameters.xml")
    s.update({"run_id": int(rid), "run_folder": run_name, "reagent_kit": reagent_kit})
    # Ensure JSON strings for jsonb parameters
    s["extras"] = json_dumps(s.get("extras") or {})
    db.execute(
        text(
            """
            INSERT INTO mdx.interop_run_summary (
                run_id, run_folder, cluster_count, cluster_count_pf, error_rate, first_cycle_intensity,
                percent_aligned, percent_gt_q30, percent_occupancy_proxy, percent_occupied,
                projected_yield_g, reads, reads_pf, yield_g, reagent_kit, extras
            ) VALUES (
                :run_id, :run_folder, :cluster_count, :cluster_count_pf, :error_rate, :first_cycle_intensity,
                :percent_aligned, :percent_gt_q30, :percent_occupancy_proxy, :percent_occupied,
                :projected_yield_g, :reads, :reads_pf, :yield_g, :reagent_kit, CAST(:extras AS jsonb)
            )
            ON CONFLICT (run_folder) DO UPDATE SET
                run_id=EXCLUDED.run_id,
                cluster_count=EXCLUDED.cluster_count,
                cluster_count_pf=EXCLUDED.cluster_count_pf,
                error_rate=EXCLUDED.error_rate,
                first_cycle_intensity=EXCLUDED.first_cycle_intensity,
                percent_aligned=EXCLUDED.percent_aligned,
                percent_gt_q30=EXCLUDED.percent_gt_q30,
                percent_occupancy_proxy=EXCLUDED.percent_occupancy_proxy,
                percent_occupied=EXCLUDED.percent_occupied,
                projected_yield_g=EXCLUDED.projected_yield_g,
                reads=EXCLUDED.reads,
                reads_pf=EXCLUDED.reads_pf,
                yield_g=EXCLUDED.yield_g,
                reagent_kit=COALESCE(EXCLUDED.reagent_kit, mdx.interop_run_summary.reagent_kit),
                extras=COALESCE(mdx.interop_run_summary.extras, '{}'::jsonb) || EXCLUDED.extras
            """
        ),
        s,
    )

    # Lanes
    lane_count = 0
    try:
        lane_count = int(getattr(summary, "lane_count")())
    except Exception:
        try:
            lane_count = int(summary.size())
        except Exception:
            lane_count = 0
    for i in range(lane_count):
        lane_obj = None
        for getter in ("lane_summary", "lane", "by_lane"):
            g = getattr(summary, getter, None)
            if callable(g):
                try:
                    lane_obj = g(i)
                    break
                except Exception:
                    continue
        if lane_obj is None:
            continue
        ld = _pack(lane_obj)
        ld.update({"run_id": int(rid), "run_folder": run_name, "lane": i + 1})
        ld["extras"] = json_dumps(ld.get("extras") or {})
        db.execute(
            text(
                """
                INSERT INTO mdx.interop_lane_metrics (
                    run_id, run_folder, lane, cluster_count, cluster_count_pf, error_rate, first_cycle_intensity,
                    percent_aligned, percent_gt_q30, percent_occupancy_proxy, percent_occupied, projected_yield_g,
                    reads, reads_pf, yield_g, extras
                ) VALUES (
                    :run_id, :run_folder, :lane, :cluster_count, :cluster_count_pf, :error_rate, :first_cycle_intensity,
                    :percent_aligned, :percent_gt_q30, :percent_occupancy_proxy, :percent_occupied, :projected_yield_g,
                    :reads, :reads_pf, :yield_g, CAST(:extras AS jsonb)
                )
                ON CONFLICT (run_folder, lane) DO UPDATE SET
                    run_id=EXCLUDED.run_id,
                    cluster_count=COALESCE(EXCLUDED.cluster_count, mdx.interop_lane_metrics.cluster_count),
                    cluster_count_pf=COALESCE(EXCLUDED.cluster_count_pf, mdx.interop_lane_metrics.cluster_count_pf),
                    error_rate=COALESCE(EXCLUDED.error_rate, mdx.interop_lane_metrics.error_rate),
                    first_cycle_intensity=COALESCE(EXCLUDED.first_cycle_intensity, mdx.interop_lane_metrics.first_cycle_intensity),
                    percent_aligned=COALESCE(EXCLUDED.percent_aligned, mdx.interop_lane_metrics.percent_aligned),
                    percent_gt_q30=COALESCE(EXCLUDED.percent_gt_q30, mdx.interop_lane_metrics.percent_gt_q30),
                    percent_occupancy_proxy=COALESCE(EXCLUDED.percent_occupancy_proxy, mdx.interop_lane_metrics.percent_occupancy_proxy),
                    percent_occupied=COALESCE(EXCLUDED.percent_occupied, mdx.interop_lane_metrics.percent_occupied),
                    projected_yield_g=COALESCE(EXCLUDED.projected_yield_g, mdx.interop_lane_metrics.projected_yield_g),
                    reads=COALESCE(EXCLUDED.reads, mdx.interop_lane_metrics.reads),
                    reads_pf=COALESCE(EXCLUDED.reads_pf, mdx.interop_lane_metrics.reads_pf),
                    yield_g=COALESCE(EXCLUDED.yield_g, mdx.interop_lane_metrics.yield_g),
                    extras=COALESCE(mdx.interop_lane_metrics.extras, '{}'::jsonb) || EXCLUDED.extras
                """
            ),
            ld,
        )

    # Persist run-level occupied limits derived from persisted lane rows.
    occ_row = db.execute(
        text(
            """
            SELECT MIN(percent_occupied) AS occ_low, MAX(percent_occupied) AS occ_high
            FROM mdx.interop_lane_metrics
            WHERE run_folder = :rf
              AND percent_occupied IS NOT NULL
            """
        ),
        {"rf": run_name},
    ).mappings().first()
    occ_low = occ_row.get("occ_low") if occ_row else None
    occ_high = occ_row.get("occ_high") if occ_row else None
    if occ_low is not None and occ_high is not None:
        db.execute(
            text(
                """
                UPDATE mdx.interop_run_summary
                SET extras = COALESCE(extras, '{}'::jsonb) || CAST(:ex AS jsonb)
                WHERE run_folder = :rf
                """
            ),
            {
                "rf": run_name,
                "ex": json_dumps(
                    {
                        "percent_occupied_lower_limit": _to_float_or_none(occ_low),
                        "percent_occupied_upper_limit": _to_float_or_none(occ_high),
                    }
                ),
            },
        )

    # Optionally advance pool status to 'pipeline'
    status_update = None
    if req.advance_status:
        target_pool_code = req.pool_code
        if not target_pool_code:
            prow = db.execute(
                text(
                    "SELECT p.pool_code FROM mdx.runs r JOIN mdx.pools p ON p.id=r.pool_id WHERE r.run_name=:rn"
                ),
                {"rn": run_name},
            ).mappings().first()
            if prow:
                target_pool_code = prow["pool_code"]
        if target_pool_code:
            try:
                from .api_pools import update_pool_status, PoolStatusUpdate
                status_update = update_pool_status(
                    target_pool_code,
                    PoolStatusUpdate(status="pipeline", reason="interop summary imported"),
                    db=db,
                    x_api_key=x_api_key,
                )
            except Exception as e:
                status_update = _status_update_error_payload(e)

    db.commit()
    # Verify counts
    sum_cnt = db.execute(text("SELECT COUNT(*) FROM mdx.interop_run_summary WHERE run_folder=:rf"), {"rf": run_name}).scalar_one()
    lane_cnt = db.execute(text("SELECT COUNT(*) FROM mdx.interop_lane_metrics WHERE run_folder=:rf"), {"rf": run_name}).scalar_one()
    return {"ok": True, "run_folder": run_name, "lanes_detected": lane_count, "summary_rows": int(sum_cnt), "lane_rows": int(lane_cnt), "status_update": status_update}


class InteropLaneOverallRequest(BaseModel):
    run_folder: str  # Folder name under INTEROP_ROOT (or absolute path)
    pool_code: Optional[str] = None
    advance_status: bool = True


@router.post("/interop-lanes")
def import_interop_lanes(
    req: InteropLaneOverallRequest,
    db: Session = Depends(get_db),
    x_api_key: Optional[str] = Header(None),
):
    """Compute per-lane overall aggregates and upsert into interop_lane_metrics.

    Aggregations: mean for Cluster Count, Density, Error Rate, % >= Q30, % Aligned, % Pf;
    max for Projected Yield G, Reads, Reads Pf.
    Lane occupancy limits are min/max of lane-level % Occupied values.
    Density, PF%, and occupancy limits are stored under extras JSON.
    """
    _require_api_key(x_api_key)
    from ..config import get_settings
    settings = get_settings()
    root = Path(settings.interop_root)
    run_path = Path(req.run_folder)
    if not run_path.is_absolute():
        run_path = root / req.run_folder
    if not run_path.exists():
        raise HTTPException(status_code=404, detail=f"Run folder not found: {run_path}")

    # Compute via pandas using interop.read/summary
    try:
        import pandas as pd  # type: ignore
        from interop import read, summary  # type: ignore
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Missing libs: {e}")

    def _norm_level(level: str) -> str:
        mapping = {
            "lane": "Lane",
            "total": "Total",
            "read": "Read",
            "nonindex": "NonIndex",
            "surface": "Surface",
        }
        return mapping.get(level.lower(), level)

    rm = read(str(run_path))
    # interop.summary is case-sensitive; normalize the level name
    df = pd.DataFrame(summary(rm, level=_norm_level("lane")))
    if "Lane" not in df.columns:
        raise HTTPException(status_code=400, detail="Lane column not found in InterOp lane summary")
    agg = {
        "Cluster Count": "mean",
        "Cluster Count Pf": "mean",
        "Density": "mean",
        "Error Rate": "mean",
        "First Cycle Intensity": "mean",
        "% >= Q30": "mean",
        "% Occupancy Proxy": "mean",
        "% Occupied": "mean",
        "Projected Yield G": "max",
        "Yield G": "max",
        "Reads": "max",
        "Reads Pf": "max",
        "% Aligned": "mean",
        "% Pf": "mean",
    }
    agg = {k: v for k, v in agg.items() if k in df.columns}
    grouped = df.groupby("Lane", as_index=False).agg(agg)
    occupied_limits = None
    if "% Occupied" in df.columns:
        occupied_limits = (
            df.groupby("Lane", as_index=False)["% Occupied"]
            .agg(percent_occupied_lower_limit="min", percent_occupied_upper_limit="max")
        )
    if occupied_limits is not None:
        grouped = grouped.merge(occupied_limits, on="Lane", how="left")

    # Ensure pool/run exist
    run_name = run_path.name
    pool_id = None
    if req.pool_code:
        pid = db.execute(
            text("INSERT INTO mdx.pools (pool_code, name) VALUES (:c,:n) ON CONFLICT (pool_code) DO NOTHING RETURNING id"),
            {"c": req.pool_code, "n": req.pool_code},
        ).scalar()
        if pid is None:
            pid = db.execute(text("SELECT id FROM mdx.pools WHERE pool_code=:c"), {"c": req.pool_code}).scalar_one()
        pool_id = int(pid)
    rid = db.execute(
        text("INSERT INTO mdx.runs (run_name, pool_id, analysed) VALUES (:r, :pool, TRUE) ON CONFLICT (run_name) DO NOTHING RETURNING id"),
        {"r": run_name, "pool": pool_id},
    ).scalar()
    if rid is None:
        rid = db.execute(text("SELECT id FROM mdx.runs WHERE run_name=:r"), {"r": run_name}).scalar_one()
    if pool_id is not None:
        db.execute(text("UPDATE mdx.runs SET pool_id=:p WHERE run_name=:r AND (pool_id IS DISTINCT FROM :p)"), {"p": pool_id, "r": run_name})
        db.execute(text("UPDATE mdx.pools SET run_folder_id=:rf WHERE id=:pid AND (run_folder_id IS DISTINCT FROM :rf)"), {"rf": run_name, "pid": pool_id})

    # Upsert per lane
    inserted = 0
    for _, row in grouped.iterrows():
        lane = int(row["Lane"]) if "Lane" in row else None
        if not lane:
            continue
        reads = float(row["Reads"]) if "Reads" in row else None
        reads_pf = float(row["Reads Pf"]) if "Reads Pf" in row else None
        percent_pf = float(row["% Pf"]) if "% Pf" in row else None
        if percent_pf is None and reads is not None and reads_pf is not None and reads > 0:
            percent_pf = (reads_pf / reads) * 100.0
        payload = {
            "run_id": int(rid),
            "run_folder": run_name,
            "lane": lane,
            "cluster_count": float(row["Cluster Count"]) if "Cluster Count" in row else None,
            "cluster_count_pf": float(row["Cluster Count Pf"]) if "Cluster Count Pf" in row else None,
            "error_rate": float(row["Error Rate"]) if "Error Rate" in row else None,
            "first_cycle_intensity": float(row["First Cycle Intensity"]) if "First Cycle Intensity" in row else None,
            "percent_gt_q30": float(row["% >= Q30"]) if "% >= Q30" in row else None,
            "percent_occupancy_proxy": float(row["% Occupancy Proxy"]) if "% Occupancy Proxy" in row else None,
            "percent_occupied": float(row["% Occupied"]) if "% Occupied" in row else None,
            "projected_yield_g": float(row["Projected Yield G"]) if "Projected Yield G" in row else None,
            "yield_g": float(row["Yield G"]) if "Yield G" in row else None,
            "reads": reads,
            "reads_pf": reads_pf,
            "percent_aligned": float(row["% Aligned"]) if "% Aligned" in row else None,
            "extras": json_dumps({
                "density": float(row["Density"]) if "Density" in row else None,
                "density_pf": float(row["Density Pf"]) if "Density Pf" in row else None,
                "percent_pf": percent_pf,
                "percent_occupied_lower_limit": float(row["percent_occupied_lower_limit"]) if "percent_occupied_lower_limit" in row else None,
                "percent_occupied_upper_limit": float(row["percent_occupied_upper_limit"]) if "percent_occupied_upper_limit" in row else None,
            }),
        }
        db.execute(
            text(
                """
                INSERT INTO mdx.interop_lane_metrics (
                  run_id, run_folder, lane, cluster_count, cluster_count_pf, error_rate, first_cycle_intensity,
                  percent_aligned, percent_gt_q30, percent_occupancy_proxy, percent_occupied, projected_yield_g,
                  reads, reads_pf, yield_g, extras
                ) VALUES (
                  :run_id, :run_folder, :lane, :cluster_count, :cluster_count_pf, :error_rate, :first_cycle_intensity,
                  :percent_aligned, :percent_gt_q30, :percent_occupancy_proxy, :percent_occupied, :projected_yield_g,
                  :reads, :reads_pf, :yield_g, CAST(:extras AS jsonb)
                )
                ON CONFLICT (run_folder, lane) DO UPDATE SET
                  run_id=EXCLUDED.run_id,
                  cluster_count=EXCLUDED.cluster_count,
                  cluster_count_pf=EXCLUDED.cluster_count_pf,
                  error_rate=EXCLUDED.error_rate,
                  first_cycle_intensity=EXCLUDED.first_cycle_intensity,
                  percent_aligned=EXCLUDED.percent_aligned,
                  percent_gt_q30=EXCLUDED.percent_gt_q30,
                  percent_occupancy_proxy=EXCLUDED.percent_occupancy_proxy,
                  percent_occupied=EXCLUDED.percent_occupied,
                  projected_yield_g=EXCLUDED.projected_yield_g,
                  reads=EXCLUDED.reads,
                  reads_pf=EXCLUDED.reads_pf,
                  yield_g=EXCLUDED.yield_g,
                  extras=COALESCE(mdx.interop_lane_metrics.extras, '{}'::jsonb) || EXCLUDED.extras
                """
            ),
            payload,
        )
        inserted += 1

    # Optionally advance pool status to 'pipeline'
    status_update = None
    if req.advance_status:
        target_pool_code = req.pool_code
        if not target_pool_code:
            prow = db.execute(
                text(
                    "SELECT p.pool_code FROM mdx.runs r JOIN mdx.pools p ON p.id=r.pool_id WHERE r.run_name=:rn"
                ),
                {"rn": run_name},
            ).mappings().first()
            if prow:
                target_pool_code = prow["pool_code"]
        if target_pool_code:
            try:
                from .api_pools import update_pool_status, PoolStatusUpdate
                status_update = update_pool_status(
                    target_pool_code,
                    PoolStatusUpdate(status="pipeline", reason="interop lanes imported"),
                    db=db,
                    x_api_key=x_api_key,
                )
            except Exception as e:
                status_update = _status_update_error_payload(e)

    # Success audit: log interop import for this run
    try:
        rid_row = db.execute(text("SELECT id, pool_id FROM mdx.runs WHERE run_name=:r"), {"r": run_name}).mappings().first()
        if rid_row:
            det = json_dumps({
                "ok": True,
                "run_folder": run_name,
                "run_id": int(rid_row["id"]),
                "pool_id": (int(rid_row["pool_id"]) if rid_row["pool_id"] is not None else None),
                "lanes_upserted": inserted,
                "status_update": status_update,
            })
            db.execute(
                text("INSERT INTO mdx.audit_logs (user_id, entity_type, entity_id, action, details) VALUES (NULL, 'run', :rid, 'interop_import', CAST(:det AS jsonb))"),
                {"rid": int(rid_row["id"]), "det": det},
            )
    except Exception:
        # Don't block on audit logging
        pass

    db.commit()
    return {"ok": True, "run_folder": run_name, "lanes_upserted": inserted, "status_update": status_update}


class FullImportRequest(BaseModel):
    pool_code: str
    samplesheet_file: str  # Relative to SAMPLESHEETS_ROOT or absolute
    run_folder: str        # Relative to INTEROP_ROOT or absolute
    import_interop_total: bool = False
    import_multiqc: bool = True
    import_coverage: bool = True


@router.post("/full")
def import_full(
    req: FullImportRequest,
    db: Session = Depends(get_db),
    x_api_key: Optional[str] = Header(None),
):
    """Orchestrate end-to-end import for a pool in the correct order.

    1) Import samplesheet (creates pool, runs, samples)
    2) Import InterOp per-lane aggregates for the run_folder
    3) Optional: Import InterOp total summary for the run_folder
    4) Import MultiQC JSON and coverage CSVs for the pool
    """
    _require_api_key(x_api_key)
    settings = get_settings()

    # Canonicalize Pool_ID casing ('Pool_' prefix)
    import re as _re_pc
    _pool_code = (req.pool_code or "").strip()
    if _re_pc.match(r"(?i)^pool_", _pool_code):
        _pool_code = "Pool_" + _pool_code[5:]

    # 1) Samplesheet import
    ss_path = Path(req.samplesheet_file)
    if not ss_path.is_absolute():
        ss_path = Path(settings.samplesheets_root) / req.samplesheet_file
    if not ss_path.exists():
        raise HTTPException(status_code=404, detail=f"Samplesheet not found: {ss_path}")

    rows = _parse_samplesheet_csv(ss_path)
    if not rows:
        raise HTTPException(status_code=400, detail="Samplesheet is empty or unreadable")

    # If pool exists, only allow when RUN_FOLDER_ID is blank (pre-generated pool)
    prow = db.execute(text("SELECT id, run_folder_id FROM mdx.pools WHERE pool_code=:c"), {"c": _pool_code}).mappings().first()
    if prow is not None:
        rf = prow.get("run_folder_id")
        rf = (rf or "").strip() if isinstance(rf, str) else rf
        has_run = (rf is not None) and (rf != "")
        if has_run:
            raise HTTPException(status_code=409, detail=f"Pool '{_pool_code}' already has a RUN_FOLDER_ID ('{rf}'); refusing duplicate import")

    # Ensure pool
    pid = db.execute(
        text("INSERT INTO mdx.pools (pool_code, name) VALUES (:c,:n) ON CONFLICT (pool_code) DO NOTHING RETURNING id"),
        {"c": _pool_code, "n": _pool_code},
    ).scalar()
    if pid is None:
        pid = db.execute(text("SELECT id FROM mdx.pools WHERE pool_code=:c"), {"c": _pool_code}).scalar_one()
    pool_id = int(pid)
    # Ensure name is set (match pool_code) if absent
    db.execute(
        text("UPDATE mdx.pools SET name=pool_code WHERE id=:pid AND (name IS NULL OR name='')"),
        {"pid": pool_id},
    )

    # Panels
    panels: dict[str, int] = {}
    distinct_panels = sorted({r.get("vpanel") for r in rows if r.get("vpanel")})
    for vp in distinct_panels:
        p = db.execute(
            text("INSERT INTO mdx.panels (ngs_panel, name) VALUES (:p,:p) ON CONFLICT (ngs_panel) DO NOTHING RETURNING id"),
            {"p": vp},
        ).scalar()
        if p is None:
            p = db.execute(text("SELECT id FROM mdx.panels WHERE ngs_panel=:p"), {"p": vp}).scalar_one()
        panels[vp] = int(p)

    # Runs in samplesheet
    run_names = sorted({r.get("run_id") for r in rows if r.get("run_id")})
    run_ids: dict[str, int] = {}
    for rn in run_names:
        sub = [r for r in rows if r.get("run_id") == rn]
        sub_panels = sorted({r.get("vpanel") for r in sub if r.get("vpanel")})
        panel_id = panels.get(sub_panels[0]) if len(sub_panels) == 1 else None
        rid = db.execute(
            text(
                """
                INSERT INTO mdx.runs (run_name, set_up_date, pool_id, pipeline, panel_id, analysed)
                VALUES (:r, NOW(), :pool, 'demo', :panel, TRUE)
                ON CONFLICT (run_name) DO NOTHING
                RETURNING id
                """
            ),
            {"r": rn, "pool": pool_id, "panel": panel_id},
        ).scalar()
        if rid is None:
            rid = db.execute(text("SELECT id FROM mdx.runs WHERE run_name=:r"), {"r": rn}).scalar_one()
        run_ids[rn] = int(rid)
        # Ensure run is associated to this pool even if it existed already
        db.execute(text("UPDATE mdx.runs SET pool_id=:p WHERE run_name=:r AND (pool_id IS DISTINCT FROM :p)"), {"p": pool_id, "r": rn})
        # Denormalized pointer on pool to this run
        db.execute(text("UPDATE mdx.pools SET run_folder_id=:rf WHERE id=:pid AND (run_folder_id IS DISTINCT FROM :rf)"), {"rf": rn, "pid": pool_id})

    # Samples
    inserted_samples = 0
    for r in rows:
        rn = r.get("run_id")
        rid = run_ids.get(rn)
        if not rid:
            continue
        msid = r.get("samp_id")
        ngs = r.get("samp_name") or msid
        tumour_type = r.get("tumour_type") or None
        tc = None
        try:
            tc_raw = r.get("tumour_content")
            tc = float(tc_raw) if tc_raw not in (None, "") else None
        except Exception:
            tc = None
        exists = db.execute(text("SELECT 1 FROM mdx.samples WHERE run_id=:run AND ngs_sample_name=:ngs LIMIT 1"), {"run": rid, "ngs": ngs}).first()
        if exists:
            continue
        # Build metadata: capture all fields not mapped to typed columns; include empty values
        used_keys = {
            "run_id","pool_id","proj_id","samp_id","samp_name","tumour_type","tumour_content","vpanel","target_bed"
        }
        md: Dict[str, Dict[str, str]] = {}
        orig_map = r.get("__orig_headers") or {}
        for k, v in r.items():
            if k == "__orig_headers" or k in used_keys:
                continue
            md[k] = {
                "value": sanitize_metadata_value(v),
                "source": orig_map.get(k, k),
                "source_norm": k,
            }

        # Resolve virtual panel VAF using target_bed panel context.
        is_wgs_override = is_somatic_wgs_override_row(r.get("seq_type"), r.get("target_bed"), r.get("vpanel"))
        vpanel_raw = (r.get("vpanel") or "").strip()
        vpanel_vaf_val = None
        vpanel_id_val = None
        if vpanel_raw and not is_wgs_override:
            ref = resolve_vpanel_reference(vpanel_raw)
            base = (ref.name if ref else vpanel_raw).strip()
            ver = (ref.version if ref else None)
            target_panel_base = canonical_target_bed_base(r.get("target_bed"))
            params = {"n": base, "panel_base": target_panel_base}
            if ver:
                row_vp = None
                for vv in version_lookup_candidates(ver):
                    row_vp = db.execute(
                        text(
                            """
                            SELECT id, vaf
                            FROM mdx.vpanels
                            WHERE LOWER(name)=LOWER(:n)
                              AND version=:v
                              AND (CAST(:panel_base AS text) IS NULL OR LOWER(panel_base) = LOWER(CAST(:panel_base AS text)))
                            ORDER BY updated_at DESC
                            LIMIT 1
                            """
                        ),
                        {**params, "v": vv},
                    ).mappings().first()
                    if row_vp:
                        break
            else:
                row_vp = db.execute(
                    text(
                        """
                        SELECT id, vaf
                        FROM mdx.vpanels
                        WHERE LOWER(name)=LOWER(:n)
                          AND (CAST(:panel_base AS text) IS NULL OR LOWER(panel_base) = LOWER(CAST(:panel_base AS text)))
                        ORDER BY version DESC, updated_at DESC
                        LIMIT 1
                        """
                    ),
                    params,
                ).mappings().first()
            if row_vp:
                vpanel_id_val = row_vp.get("id")
                vpanel_vaf_val = row_vp.get("vaf")

        # Prefer virtual panel VAF when available so thresholds are sourced
        # from the vpanel configuration rather than sheet defaults.
        desired_min_freq = None
        mf_csv = r.get("min_freq")
        try:
            if vpanel_vaf_val is not None:
                desired_min_freq = float(vpanel_vaf_val)
            elif mf_csv is not None and str(mf_csv).strip() != "":
                desired_min_freq = float(mf_csv)
        except Exception:
            desired_min_freq = None
        if is_wgs_override:
            md["workflow_override"] = "WGS"

        db.execute(
            text(
                """
                INSERT INTO mdx.samples (
                  run_id, pool_id, molecular_sample_id, ngs_sample_name, sample_name_t,
                  tumour_type, tumour_content, min_freq, vpanel, vpanel_id, target_bed, status, analysed, metadata
                ) VALUES (:run, :pool, :msid, :ngs, :ngs, :tt, :tc, :min_freq, :vpanel, :vpanel_id, :tbed, 'processing', TRUE, CAST(:metadata AS jsonb))
                """
            ),
            {
                "run": rid,
                "pool": pool_id,
                "msid": msid,
                "ngs": ngs,
                "tt": tumour_type,
                "tc": tc,
                "min_freq": desired_min_freq,
                "vpanel": vpanel_raw or None,
                "vpanel_id": int(vpanel_id_val) if vpanel_id_val else None,
                "tbed": r.get("target_bed") or None,
                "metadata": json.dumps(md),
            },
        )
        inserted_samples += 1

    # 2) InterOp lane overall for req.run_folder
    lane_res = import_interop_lanes(InteropLaneOverallRequest(run_folder=req.run_folder, pool_code=_pool_code), db=db, x_api_key=x_api_key)
    # Progress status to 'pipeline'
    try:
        from .api_pools import update_pool_status, PoolStatusUpdate
        update_pool_status(_pool_code, PoolStatusUpdate(status="pipeline", reason="interop lanes imported"), db=db, x_api_key=x_api_key)
    except Exception:
        # Non-fatal: keep going
        pass

    # 3) Optional InterOp total (native)
    total_res: Optional[dict] = None
    if req.import_interop_total:
        total_res = import_interop(InteropImportRequest(run_folder=req.run_folder, pool_code=_pool_code), db=db, x_api_key=x_api_key)

    # 4) MultiQC + coverage for pool
    pool_res = import_pool(PoolImportRequest(pool_code=_pool_code, import_multiqc=req.import_multiqc, import_coverage=req.import_coverage), db=db, x_api_key=x_api_key)
    # Progress status to 'completed'
    try:
        from .api_pools import update_pool_status, PoolStatusUpdate
        update_pool_status(_pool_code, PoolStatusUpdate(status="completed", reason="multiqc+coverage imported"), db=db, x_api_key=x_api_key)
    except Exception:
        pass

    return {
        "ok": True,
        "samplesheet": {"runs": len(run_names), "inserted_samples": inserted_samples},
        "interop_lanes": lane_res,
        "interop_total": total_res,
        "qc_imports": pool_res,
    }
