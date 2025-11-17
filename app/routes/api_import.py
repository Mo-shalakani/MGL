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


def _require_api_key(x_api_key: Optional[str]) -> None:
    settings = get_settings()
    expected = getattr(settings, "api_key", None) or "dev-api-key"
    if x_api_key != expected:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid API key")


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
        "aligned_bases_pct": aligned_bases_pct,
        "avg_alignment_cov": avg_alignment_cov,
        "aligned_reads_pct": aligned_reads_pct,
    }


@router.post("/pool")
def import_pool(
    req: PoolImportRequest,
    db: Session = Depends(get_db),
    x_api_key: Optional[str] = Header(None),
):
    _require_api_key(x_api_key)
    settings = get_settings()
    pool = req.pool_code
    results: Dict[str, Any] = {"pool": pool}

    # MultiQC import
    if req.import_multiqc:
        mqc_path = Path(settings.multiqc_root) / pool / "multiqc_data.json"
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
                raise HTTPException(status_code=400, detail=f"MultiQC import failed: {e}")
        else:
            results["multiqc"] = {"skipped": True, "reason": f"Not found: {mqc_path}"}

    # Coverage import
    if req.import_coverage:
        cov_dir = Path(settings.qc_coverage_root) / pool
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

    db.commit()
    return {"ok": True, **results}


class SamplesheetImportRequest(BaseModel):
    file: str  # Absolute path or path relative to SAMPLESHEETS_ROOT
    pool_code: Optional[str] = None
    pool_name: Optional[str] = None
    pipeline: str = "demo"


def _parse_samplesheet_csv(path: Path) -> list[dict]:
    import csv
    rows: list[dict] = []
    with path.open("r", newline="") as fh:
        class NoComment:
            def __init__(self, f):
                self.f = f
            def __iter__(self):
                for line in self.f:
                    if line.startswith("##"):
                        continue
                    yield line
        rdr = csv.DictReader(NoComment(fh))
        for r in rdr:
            rows.append(r)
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

    # Resolve pool code
    pool_code = req.pool_code or rows[0].get("pool_id") or rows[0].get("proj_id")
    if not pool_code:
        raise HTTPException(status_code=400, detail="Unable to determine pool code; pass pool_code or include pool_id/proj_id in CSV")

    # Determine runs in the file
    run_names = sorted({r.get("run_id") for r in rows if r.get("run_id")})
    if not run_names:
        raise HTTPException(status_code=400, detail="No run_id values found in samplesheet")

    # Upserts
    pool_id = db.execute(
        text("INSERT INTO pools (pool_code, name) VALUES (:c, :n) ON CONFLICT (pool_code) DO NOTHING RETURNING id"),
        {"c": pool_code, "n": req.pool_name or pool_code},
    ).scalar()
    if pool_id is None:
        pool_id = db.execute(text("SELECT id FROM pools WHERE pool_code=:c"), {"c": pool_code}).scalar_one()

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

    # Samples
    inserted = 0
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

        exists = db.execute(
            text("SELECT 1 FROM samples WHERE run_id=:run AND ngs_sample_name=:ngs LIMIT 1"),
            {"run": rid, "ngs": ngs},
        ).first()
        if exists:
            continue

        db.execute(
            text(
                """
                INSERT INTO samples (
                  run_id, pool_id, molecular_sample_id, ngs_sample_name, sample_name_t,
                  tumour_type, tumour_content, status, analysed, metadata
                ) VALUES (:run, :pool, :msid, :ngs, :ngs, :tt, :tc, 'processing', TRUE, '{}'::jsonb)
                """
            ),
            {"run": rid, "pool": pool_id, "msid": msid, "ngs": ngs, "tt": tumour_type, "tc": tc},
        )
        inserted += 1

    db.commit()
    return {"ok": True, "pool": pool_code, "runs": len(run_names), "inserted_samples": inserted}
