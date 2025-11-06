from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from pydantic import BaseModel
from typing import Any, Dict, List, Optional
from sqlalchemy import text
from sqlalchemy.orm import Session

from ..db import get_db
from ..config import get_settings


router = APIRouter(prefix="/api/mqc", tags=["multiqc"])


class IngestPayload(BaseModel):
    file_type: str  # e.g., "dragen_cov_metrics", "bclconvert_bysample", ...
    rows: Optional[List[Dict[str, Any]]] = None
    data: Optional[Dict[str, Any]] = None  # for single JSON payloads (e.g., multiqc_data.json)


ALLOWED_TYPES = {
    "multiqc_data": "mqc_multiqc_data",
    # rows-based coverage ingest (not stored as raw JSON)
    "qc_coverage": None,
}

# Limit general-stats ingestion to this allowlist of metric keys.
ALLOWED_GS_KEYS: set[str] = {
    # Read counts and duplicates
    "Total input reads",
    "Total input reads pct",
    "Number of duplicate marked reads",
    "Number of duplicate marked reads pct",
    "Number of duplicate marked and mate reads removed pct",
    "Number of unique reads (excl. duplicate marked reads) pct",
    "Reads with mate sequenced",
    "Reads with mate sequenced pct",
    "Reads without mate sequenced",
    "Reads without mate sequenced pct",
    "QC-failed reads",
    "QC-failed reads pct",
    # Mapping
    "Mapped reads",
    "Mapped reads pct",
    "Mapped reads adjusted for excluded mapping",
    "Mapped reads adjusted for excluded mapping pct",
    "Mapped reads adjusted for filtered mapping",
    "Mapped reads adjusted for filtered mapping pct",
    "Mapped reads adjusted for filtered and excluded mapping",
    "Mapped reads adjusted for filtered and excluded mapping pct",
    "Mapped reads R1",
    "Mapped reads R1 pct",
    "Mapped reads R2",
    "Mapped reads R2 pct",
    "Number of unique & mapped reads (excl. duplicate marked reads)",
    "Number of unique & mapped reads (excl. duplicate marked reads) pct",
    # Unmapped
    "Unmapped reads",
    "Unmapped reads pct",
    "Unmapped reads adjusted for filtered mapping",
    "Unmapped reads adjusted for filtered mapping pct",
    "Unmapped reads adjusted for excluded mapping",
    "Unmapped reads adjusted for excluded mapping pct",
    "Unmapped reads adjusted for filtered and excluded mapping",
    "Unmapped reads adjusted for filtered and excluded mapping pct",
    # Adjustments and pairing
    "Adjustment of reads matching non-reference decoys",
    "Adjustment of reads matching non-reference decoys pct",
    "Singleton reads (itself mapped; mate unmapped)",
    "Singleton reads (itself mapped; mate unmapped) pct",
    "Paired reads (itself & mate mapped)",
    "Paired reads (itself & mate mapped) pct",
    "Properly paired reads",
    "Properly paired reads pct",
    "Not properly paired reads (discordant)",
    "Not properly paired reads (discordant) pct",
    "Paired reads mapped to different chromosomes",
    "Paired reads mapped to different chromosomes pct",
    "Paired reads mapped to different chromosomes (MAPQ>=10)",
    "Paired reads mapped to different chromosomes (MAPQ>=10) pct",
    # MAPQ buckets
    "Reads mapping to multiple locations",
    "Reads mapping to multiple locations pct",
    "Reads with MAPQ [40:inf)",
    "Reads with MAPQ [40:inf) pct",
    "Reads with MAPQ [30:40)",
    "Reads with MAPQ [30:40) pct",
    "Reads with MAPQ [20:30)",
    "Reads with MAPQ [20:30) pct",
    "Reads with MAPQ [10:20)",
    "Reads with MAPQ [10:20) pct",
    "Reads with MAPQ [ 0:10)",
    "Reads with MAPQ [ 0:10) pct",
    "Reads with MAPQ NA (Unmapped reads)",
    "Reads with MAPQ NA (Unmapped reads) pct",
    # Indels
    "Reads with indel R1",
    "Reads with indel R1 pct",
    "Reads with indel R2",
    "Reads with indel R2 pct",
    # Bases
    "Total bases",
    "Total bases R1",
    "Total bases R2",
    "Mapped bases",
    "Mapped bases R1",
    "Mapped bases R2",
    "Soft-clipped bases",
    "Soft-clipped bases pct",
    "Soft-clipped bases R1",
    "Soft-clipped bases R1 pct",
    "Soft-clipped bases R2 pct",
    "Hard-clipped bases",
    "Hard-clipped bases pct",
    "Hard-clipped bases R1",
    "Hard-clipped bases R1 pct",
    "Hard-clipped bases R2",
    "Hard-clipped bases R2 pct",
    # Mismatch
    "Mismatched bases R1",
    "Mismatched bases R1 pct",
    "Mismatched bases R2 pct",
    "Mismatched bases R1 (excl. indels)",
    "Mismatched bases R1 (excl. indels) pct",
    "Mismatched bases R2 (excl. indels) pct",
    # Q30
    "Q30 bases",
    "Q30 bases pct",
    "Q30 bases R1",
    "Q30 bases R1 pct",
    "Q30 bases R2",
    "Q30 bases R2 pct",
    "Q30 bases (excl. dups & clipped bases)",
    # Alignments & geometry
    "Total alignments",
    "Secondary alignments",
    "Supplementary (chimeric) alignments",
    "Estimated read length",
    # Reference/target
    "Bases in reference genome",
    "Bases in target bed [% of genome]",
    "Bases in target bed [% of genome] pct",
    # Inserts
    "Insert length: mean",
    "Insert length: median",
    "Insert length: standard deviation",
    # Rates
    "DRAGEN mapping rate [mil. reads/second]",
    "Secondary alignments pct",
    "Q30 bases (excl. dups & clipped bases) pct",
    "Mapped bases R1 pct",
    "Mapped bases R2 pct",
}

def _require_api_key(x_api_key: Optional[str]) -> None:
    settings = get_settings()
    expected = getattr(settings, "api_key", None) or "dev-api-key"
    if x_api_key != expected:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid API key")


@router.post("/ingest")
def ingest(payload: IngestPayload, db: Session = Depends(get_db), x_api_key: Optional[str] = Header(None)):
    _require_api_key(x_api_key)

    file_type = payload.file_type
    table = ALLOWED_TYPES.get(file_type)
    if file_type == "qc_coverage":
        # Expect rows[] with coverage metrics per sample
        if not payload.rows:
            raise HTTPException(status_code=400, detail="Provide rows[] for qc_coverage")
        inserted = 0
        for r in payload.rows:
            name = r.get("sample_name") or r.get("Sample") or r.get("sample")
            if not name:
                continue
            row = db.execute(text("SELECT id, run_id FROM mdx.samples WHERE ngs_sample_name = :n"), {"n": name}).mappings().first()
            if not row:
                continue
            sid = row["id"]
            rid = row["run_id"]
            def pick(*keys: str):
                for k in keys:
                    if k in r:
                        return r[k]
                return None
            aligned_bases_pct = _to_num(pick(
                "Aligned bases in QC coverage region pct",
                "Aligned bases in QC coverage region (%)",
                "aligned_bases_pct",
            ))
            avg_alignment_cov = _to_num(pick(
                "Average alignment coverage over QC coverage region",
                "avg_alignment_cov",
            ))
            aligned_reads_pct = _to_num(pick(
                "Aligned reads in QC coverage region pct",
                "Aligned reads in QC coverage region (%)",
                "aligned_reads_pct",
            ))
            db.execute(
                text(
                    """
                    INSERT INTO mdx.qc_coverage_metrics (sample_id, run_id, aligned_bases_pct, avg_alignment_cov, aligned_reads_pct)
                    VALUES (:sid, :rid, :ab, :avg, :ar)
                    """
                ),
                {"sid": sid, "rid": rid, "ab": aligned_bases_pct, "avg": avg_alignment_cov, "ar": aligned_reads_pct},
            )
            inserted += 1
        db.commit()
        return {"ok": True, "inserted": inserted}
    if not table:
        raise HTTPException(status_code=400, detail="Unknown file_type")

    # For safety, reject rows[] for multiqc_data
    if payload.rows:
        raise HTTPException(status_code=400, detail="Use 'data' with multiqc_data.json contents")

    # Handle single JSON structure (multiqc_data.json)
    if payload.data is not None:
        # 1) Create import registry row
        import_info = _extract_import_info(payload.data)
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

        # 2) Store raw JSON
        db.execute(text(f"INSERT INTO mdx.{table} (import_id, data) VALUES (:imp, CAST(:data AS jsonb))"), {"imp": imp, "data": json_dumps(payload.data)})

        # 3) Build sample mapping by matching to samples.ngs_sample_name
        sample_names = _discover_sample_ids(payload.data)
        inserted = 0
        for name in sorted(sample_names):
            row = db.execute(text("SELECT id, run_id FROM mdx.samples WHERE ngs_sample_name = :n"), {"n": name}).mappings().first()
            matched = bool(row)
            db.execute(
                text(
                    """
                    INSERT INTO mdx.mqc_sample_map (import_id, external_sample_name, sample_id, matched)
                    VALUES (:imp, :name, :sid, :matched)
                    ON CONFLICT (import_id, external_sample_name) DO UPDATE SET sample_id = EXCLUDED.sample_id, matched = EXCLUDED.matched
                    """
                ),
                {"imp": imp, "name": name, "sid": (row["id"] if row else None), "matched": matched},
            )
            inserted += 1

        # 4) Extract metrics into derived tables (best-effort)
        _extract_and_upsert_metrics(db, imp)

        db.commit()
        return {"ok": True, "import_id": imp, "samples_seen": inserted}

    raise HTTPException(status_code=400, detail="Provide rows[] or data{} to ingest")


class ReprocessPayload(BaseModel):
    """
    Teaching note:
    - Use this to rebuild sample mapping and derived metrics for an import after
      creating samples (e.g., when the initial ingest happened before samples existed).
    - If `import_id` is omitted, the latest import is reprocessed.
    """
    import_id: Optional[int] = None


@router.post("/reprocess")
def reprocess(payload: ReprocessPayload, db: Session = Depends(get_db), x_api_key: Optional[str] = Header(None)):
    _require_api_key(x_api_key)

    # Determine which imports to process
    imp_ids: List[int] = []
    if payload.import_id is not None:
        imp_ids = [payload.import_id]
    else:
        row = db.execute(text("SELECT id FROM mdx.mqc_imports ORDER BY imported_at DESC LIMIT 1")).first()
        if row:
            imp_ids = [int(row[0])]
    if not imp_ids:
        raise HTTPException(status_code=404, detail="No import(s) found to reprocess")

    processed: List[dict] = []
    for imp in imp_ids:
        # Load latest raw JSON for this import
        doc = db.execute(
            text("SELECT data FROM mdx.mqc_multiqc_data WHERE import_id=:imp ORDER BY id DESC LIMIT 1"),
            {"imp": imp},
        ).scalar()
        if doc is None:
            processed.append({"import_id": imp, "status": "no_data"})
            continue
        if not isinstance(doc, dict):
            import json
            doc = json.loads(doc)

        # Rebuild sample mapping: match external names to samples.ngs_sample_name
        names = _discover_sample_ids(doc)
        matched_count = 0
        total_names = 0
        for name in sorted(names):
            total_names += 1
            row = db.execute(text("SELECT id, run_id FROM mdx.samples WHERE ngs_sample_name = :n"), {"n": name}).mappings().first()
            matched = bool(row)
            db.execute(
                text(
                    """
                    INSERT INTO mdx.mqc_sample_map (import_id, external_sample_name, sample_id, matched)
                    VALUES (:imp, :name, :sid, :matched)
                    ON CONFLICT (import_id, external_sample_name)
                    DO UPDATE SET sample_id = EXCLUDED.sample_id, matched = EXCLUDED.matched
                    """
                ),
                {"imp": imp, "name": name, "sid": (row["id"] if row else None), "matched": matched},
            )
            if matched:
                matched_count += 1

        # Re-extract metrics into derived tables
        _extract_and_upsert_metrics(db, imp)

        processed.append(
            {
                "import_id": imp,
                "names_seen": total_names,
                "names_matched": matched_count,
                "status": "ok",
            }
        )

    db.commit()
    return {"ok": True, "processed": processed}


def json_dumps(obj: Any) -> str:
    import json
    def sanitize(x: Any) -> Any:
        import math
        if isinstance(x, float):
            # Replace non-finite floats with None to satisfy PostgreSQL jsonb
            return x if math.isfinite(x) else None
        if isinstance(x, dict):
            return {k: sanitize(v) for k, v in x.items()}
        if isinstance(x, list):
            return [sanitize(v) for v in x]
        # Map common string tokens to None
        if isinstance(x, str) and x.lower() in ("nan", "inf", "infinity", "+inf", "+infinity", "-inf", "-infinity"):
            return None
        return x
    cleaned = sanitize(obj)
    return json.dumps(cleaned, separators=(",", ":"), allow_nan=False)


def _extract_import_info(doc: Dict[str, Any]) -> Dict[str, Any]:
    # Try to extract MultiQC version and source summary from the JSON root
    ver = None
    name = "multiqc_data.json"
    src_hash = None
    notes = None
    # Heuristics; keys differ by MultiQC version; safe to leave None
    if isinstance(doc, dict):
        ver = doc.get("multiqc_version") or doc.get("version")
    return {"name": name, "hash": src_hash, "ver": ver, "notes": notes}


def _discover_sample_ids(doc: Dict[str, Any]) -> set[str]:
    names: set[str] = set()

    def walk(x: Any):
        if isinstance(x, dict):
            if ("Sample" in x or "sample" in x) and isinstance(x.get("Sample") or x.get("sample"), str):
                names.add(str(x.get("Sample") or x.get("sample")))
            for k, v in x.items():
                if isinstance(v, dict) and _likely_sample_id(k):
                    names.add(str(k))
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)

    walk(doc)
    return names


def _likely_sample_id(s: str) -> bool:
    return any(ch.isdigit() for ch in s) and ("-" in s or "_" in s)


def _extract_and_upsert_metrics(db: Session, import_id: int) -> None:
    # Load raw JSON for this import
    doc = db.execute(text("SELECT data FROM mdx.mqc_multiqc_data WHERE import_id=:imp ORDER BY id DESC LIMIT 1"), {"imp": import_id}).scalar()
    if doc is None:
        return
    if not isinstance(doc, dict):
        import json
        doc = json.loads(doc)

    # Build sample map for this import
    smap = {}
    for row in db.execute(text("SELECT external_sample_name, sample_id FROM mdx.mqc_sample_map WHERE import_id=:imp"), {"imp": import_id}).mappings():
        if row["sample_id"]:
            smap[row["external_sample_name"]] = row["sample_id"]

    # Focus on 'report_general_stats_data' section only.
    # Expected structure: dict of module_name -> { sample_name -> { metric: value } }
    stats = doc.get("report_general_stats_data") if isinstance(doc, dict) else None
    if stats is None:
        return

    # Aggregate per-sample metrics from general stats. Two known shapes:
    # 1) list[dict]: each dict maps sample_name -> { metric: value }
    # 2) dict[module_name -> dict(sample_name -> { metric: value })]
    from collections import defaultdict
    per_sample: dict[str, dict[str, Any]] = defaultdict(dict)

    if isinstance(stats, list):
        for block in stats:
            if not isinstance(block, dict):
                continue
            for sample_name, metrics in block.items():
                if not isinstance(metrics, dict):
                    continue
                for k, v in metrics.items():
                    per_sample[str(sample_name)][str(k)] = _to_num(v) if isinstance(v, (int, float, str)) else v
    elif isinstance(stats, dict):
        for module_name, module_data in stats.items():
            if not isinstance(module_data, dict):
                continue
            for sample_name, metrics in module_data.items():
                if not isinstance(metrics, dict):
                    continue
                for k, v in metrics.items():
                    per_sample[str(sample_name)][f"{module_name}.{k}"] = _to_num(v) if isinstance(v, (int, float, str)) else v
    else:
        return

    # Insert a single JSON document per matched sample with only allowed keys
    for name, metrics in per_sample.items():
        sid = smap.get(name)
        if not sid:
            continue
        rid = db.execute(text("SELECT run_id FROM mdx.samples WHERE id=:sid"), {"sid": sid}).scalar()
        # Filter metrics to the allowlist
        filtered = {k: v for k, v in metrics.items() if k in ALLOWED_GS_KEYS}
        if not filtered:
            continue
        db.execute(
            text("INSERT INTO mdx.mqc_general_stats (import_id, sample_id, run_id, data) VALUES (:imp, :sid, :rid, CAST(:data AS jsonb))"),
            {"imp": import_id, "sid": sid, "rid": rid, "data": json_dumps(filtered)},
        )


def _to_num(val: Any) -> Any:
    try:
        if isinstance(val, str):
            v = val.strip().replace('%','')
            if v.lower() in ("nan","inf","infinity","-inf","-infinity"):
                return None
            if v == '':
                return None
            if any(ch in v for ch in ('.','e','E')):
                return float(v)
            return int(v)
        if isinstance(val, (int, float)):
            import math
            return val if (isinstance(val, int) or math.isfinite(val)) else None
    except Exception:
        return None
    return None


def _maybe_upsert_cov_metrics(*args, **kwargs):
    return None
