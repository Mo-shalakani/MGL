from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Form, BackgroundTasks, Query
from fastapi import UploadFile, File
from sqlalchemy import text
from sqlalchemy.orm import Session
from pathlib import Path
from datetime import datetime
from io import BytesIO
import csv
import math
import re
import zipfile
from urllib.parse import urlencode

from ..db import get_db
from ..config import get_settings
from ..security.auth import require_auth
from ..templates import templates
from ..security.csrf import CSRF_COOKIE_NAME, ensure_csrf_cookie
from ..services.brca_matcher import match_brca_rows_for_report
from ..services.mcodes_resolver import (
    apply_mcodes_tumourtype_overrides,
    normalize_uploaded_any_tumour_type,
)
from ..services.sample_classification import is_technical_sample
from ..services.run_parameters import parse_reagent_kit_from_run_parameters
from ..services.samplesheet_hygiene import (
    find_embedded_newline_columns,
    sanitize_metadata_value,
)
from ..services.technical_transfer import (
    TechnicalTransferError,
    submit_pool_transfers,
)
from ..services.vpanel_genelist_export import export_pool_vpanel_genelists
from ..vpanel_labels import (
    canonical_allowed_panel_label_versioned,
    parse_allowed_panel_label,
    base_from_allowed_panel_label,
    canonical_target_bed_base,
    is_somatic_wgs_override_row,
    is_unversioned_somatic_bed,
    resolve_vpanel_reference,
    version_lookup_candidates,
)
import json as _json
from trenda.mgl_database import MGL_TRENDA_SQL, build_trenda_dataframe


router = APIRouter(tags=["pages"])


TRENDA_HOME_METRICS = [
    "% >= Q30",
    "Yield G",
    "Error Rate",
    "% Aligned",
    "% Read Pf",
    "Cluster Count",
    "Cluster Count Pf",
    "First Cycle Intensity",
    "% Occupied",
    "Reads",
    "Projected Yield G",
]

CLINICALLY_VALIDATED_TRENDA_METRICS = {
    "% >= Q30",
    "Yield G",
    "Error Rate",
    "% Aligned",
    "% Read Pf",
}

TRENDA_YIELD_G_ACCEPTANCE_BY_REAGENT = {
    "1.5b": 500,
    "sp300": 200,
    "s1300": 500,
}

MONTH_SEARCH_RE = re.compile(
    r"\b(jan|january|feb|february|mar|march|apr|april|may|jun|june|jul|july|"
    r"aug|august|sep|sept|september|oct|october|nov|november|dec|december)\b",
    re.I,
)


def _normalize_trenda_reagent(value: object) -> str:
    reagent = str(value or "").strip().lower()
    if "1.5b" in reagent:
        return "1.5b"
    if "sp300" in reagent:
        return "sp300"
    if "s1300" in reagent:
        return "s1300"
    return reagent or "unknown"


def _json_safe_value(value):
    """Convert pandas/numpy/decimal-like values into template JSON values."""
    try:
        import pandas as _pd
        if _pd.isna(value):
            return None
    except Exception:
        if value is None:
            return None
    try:
        if hasattr(value, "item"):
            value = value.item()
    except Exception:
        pass
    return value


def _home_search_text(*parts: object) -> str:
    return " ".join(str(part or "").strip().lower() for part in parts if str(part or "").strip())


def _home_date_search_terms(value: object) -> str:
    if not value:
        return ""
    terms: list[str] = []
    dt: datetime | None = None
    if isinstance(value, datetime):
        dt = value
    else:
        raw = str(value or "").strip()
        if raw:
            terms.append(raw)
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except Exception:
            dt = None
    if dt is not None:
        short_year = str(dt.year)[-2:]
        terms.extend(
            [
                dt.isoformat(),
                dt.strftime("%Y-%m-%d %H:%M"),
                dt.strftime("%Y-%m-%d"),
                dt.strftime("%d/%m/%Y %H:%M"),
                dt.strftime("%d/%m/%Y"),
                dt.strftime("%d-%m-%Y %H:%M"),
                dt.strftime("%d-%m-%Y"),
                dt.strftime("%d %b %Y"),
                dt.strftime("%d %B %Y"),
                f"{dt.day}/{dt.month}/{dt.year}",
                f"{dt.day}/{dt.month}/{short_year}",
                f"{dt.day}-{dt.month}-{dt.year}",
                f"{dt.day}-{dt.month}-{short_year}",
            ]
        )
    return _home_search_text(*terms)


def _is_date_like_home_search(value: str) -> bool:
    q = (value or "").strip().lower()
    if not q:
        return False
    if re.match(r"^(pool|run|status|pipeline|sample|samples):", q):
        return False
    if re.match(r"^(date|last|last-run|last_run|lastrun):", q):
        return True
    if re.match(r"^(19|20)\d{2}$", q):
        return True
    if re.match(r"^(19|20)\d{2}[-/.]\d{1,2}([-/\.]\d{1,2})?$", q):
        return True
    if re.match(r"^\d{1,2}[-/.]\d{1,2}([-/\.]\d{2,4})?$", q):
        return True
    return bool(MONTH_SEARCH_RE.search(q) and re.search(r"\d", q))


def _home_pool_field_text(pool: dict, field: str) -> str:
    if field == "last":
        return _home_date_search_terms(pool.get("last_run_at"))
    if field == "pool":
        return _home_search_text(pool.get("pool_code"))
    if field == "run":
        return _home_search_text(pool.get("run_folder_id"))
    if field == "status":
        return _home_search_text(pool.get("status"))
    if field == "pipeline":
        return _home_search_text(pool.get("pipeline"))
    if field in {"sample", "samples"}:
        return _home_search_text(pool.get("sample_count"))
    return _home_search_text(
        pool.get("pool_code"),
        pool.get("status"),
        pool.get("pipeline"),
        pool.get("run_folder_id"),
        pool.get("sample_count"),
        _home_date_search_terms(pool.get("last_run_at")),
    )


def _home_trenda_field_text(row: dict, field: str) -> str:
    if field == "last":
        return _home_date_search_terms(row.get("run_date"))
    if field == "pool":
        return _home_search_text(row.get("pool_id"))
    if field == "run":
        return _home_search_text(row.get("run_name"))
    if field == "pipeline":
        return _home_search_text(row.get("pipeline"))
    return _home_search_text(
        row.get("machine"),
        row.get("run_name"),
        row.get("run_date"),
        _home_date_search_terms(row.get("run_date")),
        row.get("pool_id"),
        row.get("pipeline"),
        row.get("side"),
        row.get("reagent_kit"),
        row.get("samplesheet_match"),
        *(row.get(metric) for metric in TRENDA_HOME_METRICS),
    )


def _home_token_matches(pool: dict | None, trend_row: dict | None, token: str) -> bool:
    field_match = re.match(r"^(date|last|last-run|last_run|lastrun|pool|run|status|pipeline|sample|samples):(.+)$", token)
    field_aliases = {
        "date": "last",
        "last-run": "last",
        "last_run": "last",
        "lastrun": "last",
        "sample": "samples",
    }
    if field_match:
        field = field_aliases.get(field_match.group(1), field_match.group(1))
        needle = field_match.group(2)
        return (
            (pool is not None and needle in _home_pool_field_text(pool, field))
            or (trend_row is not None and needle in _home_trenda_field_text(trend_row, field))
        )
    if _is_date_like_home_search(token):
        return (
            (pool is not None and token in _home_pool_field_text(pool, "last"))
            or (trend_row is not None and token in _home_trenda_field_text(trend_row, "last"))
        )
    return (
        (pool is not None and token in _home_pool_field_text(pool, "all"))
        or (trend_row is not None and token in _home_trenda_field_text(trend_row, "all"))
    )


def _home_matches_query(pool: dict | None, trend_rows: list[dict], query: str) -> bool:
    q = (query or "").strip().lower()
    if not q:
        return True
    tokens = [token for token in re.split(r"\s+", q) if token]
    if not tokens:
        return True
    if not trend_rows:
        return all(_home_token_matches(pool, None, token) for token in tokens)
    return any(all(_home_token_matches(pool, row, token) for token in tokens) for row in trend_rows)


def _load_trenda_rows_for_ui(db: Session, *, pool_code: str | None = None) -> list[dict]:
    """Return DB-backed TrendA rows for integrated MarsGenLab screens.

    Teaching note:
    - This uses the integrated TrendA DB mapping directly, so home and pool
      overview plots are always based on the current MarsGenLab database.
    - Integrated TrendA intentionally includes every machine in MGL.
    """
    rows = db.execute(text(MGL_TRENDA_SQL)).mappings().all()
    df = build_trenda_dataframe(rows, machine_filter=None)
    if pool_code:
        df = df[df["Pool ID"].astype(str) == str(pool_code)].copy()

    out: list[dict] = []
    for idx, record in df.reset_index(drop=True).iterrows():
        item: dict[str, object] = {
            "row_id": int(idx) + 1,
            "run_id": int(idx) + 1,
            "machine": _json_safe_value(record.get("Machine")),
            "run_name": _json_safe_value(record.get("Run Name")),
            "run_date": _json_safe_value(record.get("Date")),
            "pool_id": _json_safe_value(record.get("Pool ID")),
            "pipeline": _json_safe_value(record.get("Pipeline")),
            "side": _json_safe_value(record.get("Side")),
            "reagent_kit": _json_safe_value(record.get("Reagent Kit")),
            "samplesheet_match": _json_safe_value(record.get("Samplesheet Match")),
        }
        for metric in TRENDA_HOME_METRICS:
            item[metric] = _json_safe_value(record.get(metric))
        out.append(item)
    return out


def _latest_trenda_by_pool(rows: list[dict]) -> dict[str, dict]:
    latest: dict[str, dict] = {}
    for row in rows:
        pool_code = str(row.get("pool_id") or "").strip()
        if not pool_code:
            continue
        current = latest.get(pool_code)
        if current is None or str(row.get("run_date") or "") >= str(current.get("run_date") or ""):
            latest[pool_code] = row
    return latest


def _build_trenda_lj_stats(rows: list[dict]) -> dict[str, dict[str, float] | None]:
    stats: dict[str, dict[str, float] | None] = {}
    for metric in TRENDA_HOME_METRICS:
        values: list[float] = []
        for row in rows:
            value = row.get(metric)
            if isinstance(value, bool):
                continue
            if isinstance(value, (int, float)) and not math.isnan(value):
                values.append(float(value))
        if not values:
            stats[metric] = None
            continue
        mean = sum(values) / len(values)
        variance = sum((v - mean) ** 2 for v in values) / len(values)
        stats[metric] = {"mean": mean, "sd": math.sqrt(variance)}
    return stats


def _build_trenda_lj_stats_by_machine(rows: list[dict]) -> dict[str, dict[str, dict[str, float] | None]]:
    by_machine: dict[str, list[dict]] = {}
    for row in rows:
        machine = str(row.get("machine") or "Unknown").strip()
        if not machine:
            machine = "Unknown"
        by_machine.setdefault(machine, []).append(row)

    return {machine: _build_trenda_lj_stats(machine_rows) for machine, machine_rows in by_machine.items()}


def _calculate_trenda_overall_performance(row: dict, stats: dict[str, dict[str, float] | None]) -> dict[str, str]:
    low = 0
    used = 0
    for metric in TRENDA_HOME_METRICS:
        if metric not in CLINICALLY_VALIDATED_TRENDA_METRICS:
            continue
        value = row.get(metric)
        if isinstance(value, bool):
            continue
        if not isinstance(value, (int, float)) or math.isnan(value):
            continue
        used += 1

        if metric == "% Aligned":
            numeric_value = float(value)
            if numeric_value < 0.66 or numeric_value > 2.66:
                low += 1
            continue

        if metric == "% >= Q30":
            if float(value) <= 85:
                low += 1
            continue

        if metric == "Error Rate":
            if float(value) > 1:
                low += 1
            continue

        if metric == "% Read Pf":
            if float(value) <= 75:
                low += 1
            continue

        if metric == "Yield G":
            reagent = _normalize_trenda_reagent(row.get("reagent_kit"))
            acceptance_min = TRENDA_YIELD_G_ACCEPTANCE_BY_REAGENT.get(reagent)
            if acceptance_min is None:
                used -= 1
                continue
            if float(value) <= acceptance_min:
                low += 1
            continue

    if not used:
        return {
            "label": "No data",
            "cls": "lj-nd",
            "title": "No validated TrendA metrics available for comparison.",
        }
    if low:
        return {
            "label": "Low",
            "cls": "lj-low",
            "title": f"{low} validated metric(s) outside the acceptable range.",
        }
    return {
        "label": "Within range",
        "cls": "lj-ok",
        "title": "Within the accepted range across available metrics.",
    }


_TRACKER_FALLBACK_HEADERS = [
    "Molecular number",
    "2nd Identifier",
    "MD DNA Qubit concentration",
    "Tumour Content",
    "Min Allele Frequency",
    "Panel",
    "1st Check Assigned To",
    "2nd Check Assigned To",
    "1st Check Completed By",
    "2nd Check Completed By",
    "Authorised",
    "Date received",
    "Date Reported",
    "TAT",
    "SNP assay run ID",
    "PanCancer Run ID (if applicable)",
    "Comment",
]


def _pick_sample_display_id(sample_row: dict) -> str:
    """Return the same sample label convention used by report status/audit payloads."""
    return (
        (sample_row.get("molecular_sample_id") or "").strip()
        or (sample_row.get("ngs_sample_name") or "").strip()
        or str(sample_row.get("sample_id") or sample_row.get("id") or "").strip()
    )


def _apply_epic_specimen_source_mapping(rows: list[dict], db: Session) -> None:
    """Translate Epic specimen-source IDs into persisted PCGR tumour_type values.

    Teaching note:
    - Epic uploads arrive with ``tumour_type`` carrying a specimen-source ID.
    - The downstream SQL sample row and exported HPC CSV should both use the
      resolved ``pcgrcode`` so later external exports do not depend on
      re-deriving the mapping.
    - We keep ``specimensourcedescription`` alongside the converted code when a
      mapping exists because the HPC artifact includes that descriptive column.
    """
    if not rows:
        return

    cache: dict[str, tuple[str | None, str]] = {}
    for row in rows:
        raw_tumour_type = str(row.get("tumour_type") or "").strip()
        if not raw_tumour_type:
            row["tumour_type"] = "0|Any"
            row["specimensourcedescription"] = row.get("specimensourcedescription") or ""
            continue

        cached = cache.get(raw_tumour_type)
        if cached is None:
            mapped = db.execute(
                text(
                    """
                    SELECT pcgrcode, specimen_source_description
                    FROM mdx.epic_specimen_source
                    WHERE specimen_source_id::text = :id
                    LIMIT 1
                    """
                ),
                {"id": raw_tumour_type},
            ).mappings().first()
            if mapped:
                cached = (
                    (mapped.get("pcgrcode") or "").strip() or None,
                    (mapped.get("specimen_source_description") or "").strip(),
                )
            else:
                cached = (None, "")
            cache[raw_tumour_type] = cached

        pcgrcode, specimen_desc = cached
        if pcgrcode:
            row["tumour_type"] = pcgrcode
        else:
            row["tumour_type"] = normalize_uploaded_any_tumour_type(raw_tumour_type)
        row["specimensourcedescription"] = specimen_desc or row.get("specimensourcedescription") or ""


def _find_latest_sample_report_file(pool_code: str, sample_id_hint: str) -> Path | None:
    """Resolve the strict technical-report PDF path for one sample.

    Expected layout:
    001.reports/<POOL>/Reports/<SAMPLE_ID>/<SAMPLE_ID>*.pdf
    """
    sample_token = (sample_id_hint or "").strip()
    if not pool_code or not sample_token:
        return None
    if "/" in sample_token or "\\" in sample_token or ".." in sample_token:
        return None

    settings = get_settings()
    pool_root = Path(settings.report_formatter_root.rstrip("/")) / "001.reports" / str(pool_code)
    if not pool_root.exists():
        return None

    report_dir = pool_root / "Reports" / sample_token
    if not report_dir.exists() or not report_dir.is_dir():
        return None
    try:
        candidates = [
            fp
            for fp in report_dir.glob(f"{sample_token}*.pdf")
            if fp.is_file()
        ]
    except Exception:
        return None
    if not candidates:
        return None
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return candidates[0]


def _build_proc_status_from_audits(audit_payloads: list[dict]) -> dict[str, dict]:
    """Build per-sample processing status from one or more format_reports audits.

    Teaching note:
    - We keep the latest seen result per sample by iterating payloads in
      descending recency and writing each sample once.
    - This preserves pool-wide visibility after targeted single-sample reruns.
    """
    out: dict[str, dict] = {}
    for audit in audit_payloads:
        if not isinstance(audit, dict):
            continue
        for item in (audit.get("results") or []):
            sid = str(item.get("sample") or "").strip()
            if not sid or sid in out:
                continue
            out[sid] = {
                "genelist_ok": bool(item.get("genelist_ok")),
                "report_ok": (item.get("returncode") == 0),
            }
    return out


def _load_proc_status_for_pool(db: Session, pool_id: int) -> dict[str, dict]:
    """Load merged technical-report processing status for a pool."""
    try:
        audit_rows = db.execute(
            text(
                "SELECT details FROM mdx.audit_logs "
                "WHERE entity_type='pool' AND entity_id=:pid AND action='format_reports' "
                "ORDER BY created_at DESC LIMIT 200"
            ),
            {"pid": pool_id},
        ).scalars().all()
        parsed_audits: list[dict] = []
        for audit in audit_rows or []:
            if not audit:
                continue
            if not isinstance(audit, dict):
                import json as _j
                try:
                    audit = _j.loads(audit)
                except Exception:
                    continue
            if isinstance(audit, dict):
                parsed_audits.append(audit)
        return _build_proc_status_from_audits(parsed_audits)
    except Exception:
        return {}


def _parse_float_or_none(raw) -> float | None:
    if raw is None:
        return None
    txt = str(raw).strip()
    if not txt:
        return None
    try:
        return float(txt)
    except Exception:
        return None


def _normalize_vpanel_gene_query(raw: str | None) -> list[str]:
    """Parse the comma-separated vPanel gene search box into unique symbols."""
    if not raw:
        return []
    terms: list[str] = []
    for token in re.split(r"[\s,]+", raw.strip()):
        gene = token.strip().upper()
        if gene and gene not in terms:
            terms.append(gene)
    return terms


def _normalize_brca_display_label(raw: str | None) -> str:
    """Map legacy BRCA_Blend labels to the current GermPosCtrl wording."""
    txt = (raw or "").strip()
    if not txt:
        return ""
    return re.sub(r"(?i)\bbrca[_\s-]*blend\b", "GermPosCtrl", txt)


def _load_brca_gene_report_means(
    report_path: Path | None,
    *,
    overall_mean_cov_path: Path | None = None,
    preferred_control_label: str = "GermPosCtrl",
) -> dict:
    """Parse the gene report file and extract BRCA1/BRCA2/control means."""
    if report_path is None:
        return {
            "brca_gene_report_file": None,
            "brca1_mean": None,
            "brca2_mean": None,
            "brca_blend_mean_depth": None,
            "brca_blend_label": preferred_control_label,
            "brca_gene_report_error": "Gene report file not found",
        }
    if not report_path.exists():
        return {
            "brca_gene_report_file": str(report_path),
            "brca1_mean": None,
            "brca2_mean": None,
            "brca_blend_mean_depth": None,
            "brca_blend_label": preferred_control_label,
            "brca_gene_report_error": "Gene report file not found",
        }
    try:
        brca1_mean = None
        brca2_mean = None
        brca_blend_mean_depth = None
        brca_blend_label = preferred_control_label
        with report_path.open("r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh, delimiter="\t")
            for row in reader:
                gene_raw = str(row.get("Gene") or row.get("gene") or row.get("Gene Name") or "").strip()
                gene_key = re.sub(r"[\s_-]+", "", gene_raw).upper()
                mean_val = _parse_float_or_none(row.get("Mean Depth") or row.get("Mean") or row.get("mean"))
                if gene_key == "BRCA1":
                    brca1_mean = mean_val
                elif gene_key == "BRCA2":
                    brca2_mean = mean_val
                elif gene_key in {"BRCABLEND", "GERMPOSCTRL"}:
                    # Preserve source-specific control naming for display.
                    if gene_key == "BRCABLEND":
                        brca_blend_label = "BRCA_Blend"
                    elif gene_key == "GERMPOSCTRL":
                        brca_blend_label = "GermPosCtrl"
        if overall_mean_cov_path is not None and overall_mean_cov_path.exists():
            with overall_mean_cov_path.open("r", encoding="utf-8-sig", newline="") as fh:
                for raw_line in fh:
                    line = (raw_line or "").strip()
                    if not line:
                        continue
                    if "," in line:
                        brca_blend_mean_depth = _parse_float_or_none(line.rsplit(",", 1)[1])
                    if brca_blend_mean_depth is None:
                        parts = [p.strip() for p in line.split(",")]
                        for part in reversed(parts):
                            brca_blend_mean_depth = _parse_float_or_none(part)
                            if brca_blend_mean_depth is not None:
                                break
                    break
        return {
            "brca_gene_report_file": str(report_path),
            "brca1_mean": brca1_mean,
            "brca2_mean": brca2_mean,
            "brca_blend_mean_depth": brca_blend_mean_depth,
            "brca_blend_label": brca_blend_label,
            "brca_gene_report_error": None,
        }
    except Exception as exc:
        return {
            "brca_gene_report_file": str(report_path),
            "brca1_mean": None,
            "brca2_mean": None,
            "brca_blend_mean_depth": None,
            "brca_blend_label": preferred_control_label,
            "brca_gene_report_error": str(exc),
        }


def _find_brca_gene_report_file(stats_root: Path, sample_id_hint: str) -> Path | None:
    """Locate the per-sample gene report, tolerating legacy filename variants."""
    sample = (sample_id_hint or "").strip()
    candidates = [
        stats_root / f"{sample}.gene-report.tsv",
        stats_root / f"{sample}.gene.report.tsv",
    ]
    rp = next((p for p in candidates if p.exists()), None)
    if rp is None and sample:
        # Keep a backward-compatible fallback for files with extra suffixes.
        try:
            rp = next(
                (
                    p
                    for p in sorted(stats_root.glob("*.tsv"))
                    if sample.lower() in p.name.lower()
                    and ("gene-report.tsv" in p.name.lower() or "gene.report.tsv" in p.name.lower())
                ),
                None,
            )
        except Exception:
            rp = None
    return rp


def _normalize_brca_stats_sample_key(raw: str | None) -> str:
    txt = (raw or "").strip().lower()
    if not txt:
        return ""
    txt = re.sub(r"(?i)\bbrca[_\s-]*blend\b", "control", txt)
    txt = re.sub(r"(?i)\bgerm[_\s-]*pos[_\s-]*ctrl\b", "control", txt)
    txt = re.sub(r"[^a-z0-9]+", "", txt)
    return txt


def _find_brca_overall_mean_cov_file(stats_root: Path, sample_id_hint: str) -> Path | None:
    """Locate the overall-coverage csv for BRCA control samples.

    Teaching note:
    - Somatic/germline file naming can differ in the sample token (e.g.
      BRCA_Blend vs GermPosCtrl), so we normalize both labels to a common key.
    """
    sample = (sample_id_hint or "").strip()
    if not stats_root.exists():
        return None

    explicit_variants = {
        sample,
        re.sub(r"(?i)\bbrca[_\s-]*blend\b", "GermPosCtrl", sample),
        re.sub(r"(?i)\bgerm[_\s-]*pos[_\s-]*ctrl\b", "BRCA_Blend", sample),
    }
    for token in explicit_variants:
        if not token:
            continue
        p = stats_root / f"{token}.qc-coverage-region-1_overall_mean_cov.csv"
        if p.exists():
            return p

    target_key = _normalize_brca_stats_sample_key(sample)
    try:
        candidates = sorted(stats_root.glob("*.qc-coverage-region-1_overall_mean_cov.csv"))
    except Exception:
        candidates = []
    if not candidates:
        return None
    if not target_key:
        return candidates[0]

    best_path: Path | None = None
    best_score = -1
    for p in candidates:
        stem = p.name
        stem = re.sub(r"(?i)\.qc-coverage-region-1_overall_mean_cov\.csv$", "", stem)
        cand_key = _normalize_brca_stats_sample_key(stem)
        if not cand_key:
            continue
        score = 0
        if cand_key == target_key:
            score = 1000
        elif target_key in cand_key or cand_key in target_key:
            score = 500 + min(len(target_key), len(cand_key))
        if score > best_score:
            best_score = score
            best_path = p
    return best_path


def _build_vpanel_gene_filters(raw: str | None) -> tuple[list[str], dict[str, str]]:
    """Build SQL filter fragments for an AND-based vPanel gene search."""
    genes = _normalize_vpanel_gene_query(raw)
    filters: list[str] = []
    params: dict[str, str] = {}
    for idx, gene in enumerate(genes):
        key = f"gene_{idx}"
        filters.append(
            f"EXISTS (SELECT 1 FROM unnest(COALESCE(v.genes, ARRAY[]::text[])) AS g WHERE upper(g) = :{key})"
        )
        params[key] = gene
    return filters, params


def _load_pool_brca_checks(db: Session, pool_row: dict) -> list[dict]:
    """Load BRCA blend checks for a pool from 001.reports files.

    Returns a list of per-sample report payloads ready for template rendering.
    """
    status = str(pool_row.get("status") or "").strip().lower()
    if status not in ("completed", "processed"):
        return []

    pool_code = str(pool_row.get("pool_code") or "").strip()
    if not pool_code:
        return []

    settings = get_settings()
    report_root = (
        Path(settings.report_formatter_root.rstrip("/"))
        / "001.reports"
        / pool_code
    )
    variants_root = report_root / "Variants"
    stats_root = report_root / "Stats"
    if not variants_root.exists():
        return []

    def _preferred_control_label(report_file: Path, sample_id_hint: str) -> str:
        merged = f"{report_file.name} {sample_id_hint}".lower()
        if "brca_blend" in merged or "brcablend" in merged:
            return "BRCA_Blend"
        if "germposctrl" in merged:
            return "GermPosCtrl"
        return "GermPosCtrl"

    def _load_brca_gene_means(sample_id_hint: str, *, preferred_control_label: str) -> dict:
        if not stats_root.exists():
            return {
                "brca_gene_report_file": None,
                "brca1_mean": None,
                "brca2_mean": None,
                "brca_blend_mean_depth": None,
                "brca_blend_label": preferred_control_label,
                "brca_gene_report_error": "Gene report file not found",
            }
        rp = _find_brca_gene_report_file(stats_root, sample_id_hint)
        if rp is None:
            return {
                "brca_gene_report_file": None,
                "brca1_mean": None,
                "brca2_mean": None,
                "brca_blend_mean_depth": None,
                "brca_blend_label": preferred_control_label,
                "brca_gene_report_error": "Gene report file not found",
            }
        return _load_brca_gene_report_means(
            rp,
            overall_mean_cov_path=_find_brca_overall_mean_cov_file(stats_root, sample_id_hint),
            preferred_control_label=preferred_control_label,
        )

    out: list[dict] = []
    # Filter to BRCA blend tumour reports only.
    # We accept both the legacy BRCA_Blend naming and the newer GermPosCtrl label.
    # Prefer the known folder layout first (<Variants>/<sample>/<sample>.vcf.vaf.report)
    # to avoid expensive deep recursion on large/shared filesystems.
    direct_children = [
        p
        for p in variants_root.glob("*/*.vcf.vaf.report")
        if ("brca_blend-t" in p.name.lower()) or ("germposctrl" in p.name.lower())
    ]
    report_files = sorted(direct_children)
    if not report_files:
        # Backward-compatible fallback for legacy deeper trees.
        report_files = sorted(
            p
            for p in variants_root.rglob("*.vcf.vaf.report")
            if ("brca_blend-t" in p.name.lower()) or ("germposctrl" in p.name.lower())
        )
    for rp in report_files:
        try:
            match = match_brca_rows_for_report(db, pool_code=pool_code, report_file=rp)
            preferred_label = _preferred_control_label(rp, match.sample_id_hint)
            gene_means = _load_brca_gene_means(
                match.sample_id_hint,
                preferred_control_label=preferred_label,
            )
            rows = []
            matched_count = 0
            for r in match.rows:
                if r.matched:
                    matched_count += 1
                rows.append(
                    {
                        "gene": r.gene,
                        "position": r.position,
                        "table_variant": r.table_variant,
                        "report_variant": r.report_variant,
                        "vaf": r.vaf,
                        "depth": r.depth,
                        "alt_depth": r.alt_depth,
                        "expected_frequency_text": r.expected_frequency_text,
                        "low_text": r.low_text,
                        "high_text": r.high_text,
                        "match_strategy": r.match_strategy,
                        "matched": r.matched,
                    }
                )
            out.append(
                {
                    "sample_id_hint": match.sample_id_hint,
                    "pipeline_type": match.pipeline_type,
                    "selected_altfreq_column": match.selected_altfreq_column,
                    "column_contains_sample_id": match.column_contains_sample_id,
                    "report_file": match.report_file,
                    "rows": rows,
                    "rows_total": len(rows),
                    "rows_matched": matched_count,
                    "brca_gene_report_file": gene_means.get("brca_gene_report_file"),
                    "brca1_mean": gene_means.get("brca1_mean"),
                    "brca2_mean": gene_means.get("brca2_mean"),
                    "brca_blend_mean_depth": gene_means.get("brca_blend_mean_depth"),
                    "brca_blend_label": gene_means.get("brca_blend_label") or preferred_label,
                    "display_sample_id_hint": _normalize_brca_display_label(match.sample_id_hint) or match.sample_id_hint,
                    "brca_gene_report_error": gene_means.get("brca_gene_report_error"),
                }
            )
        except Exception as exc:
            out.append(
                {
                    "sample_id_hint": rp.name.replace(".vcf.vaf.report", ""),
                    "pipeline_type": str(pool_row.get("pipeline") or "").strip().lower(),
                    "selected_altfreq_column": None,
                    "column_contains_sample_id": False,
                    "report_file": str(rp),
                    "rows": [],
                    "rows_total": 0,
                    "rows_matched": 0,
                    "brca_gene_report_file": None,
                    "brca1_mean": None,
                    "brca2_mean": None,
                    "brca_blend_mean_depth": None,
                    "brca_blend_label": _preferred_control_label(rp, rp.name),
                    "brca_gene_report_error": None,
                    "display_sample_id_hint": _normalize_brca_display_label(rp.name.replace(".vcf.vaf.report", "")) or rp.name.replace(".vcf.vaf.report", ""),
                    "error": str(exc),
                }
            )
    return out


def _tracker_template_headers(settings) -> list[str]:
    # Teaching note:
    # - Use the checked-in template as source of truth for column order so UI
    #   downloads always align with lab expectations.
    template_path = Path(settings.resources_root) / "Tracker_template.csv"
    if not template_path.exists():
        template_path = Path("7.resources") / "Tracker_template.csv"
    try:
        with template_path.open("r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.reader(fh)
            row = next(reader, None)
            if row:
                return [str(x).strip() for x in row]
    except Exception:
        pass
    return list(_TRACKER_FALLBACK_HEADERS)


def _first_non_empty(md: dict, keys: list[str]) -> str:
    for key in keys:
        val = md.get(key)
        if val is None:
            continue
        txt = str(val).strip()
        if txt:
            return txt
    return ""


def _tracker_ids_from_sample_name(sample_name: str) -> tuple[str, str]:
    raw = (sample_name or "").strip()
    if not raw:
        return "", ""
    parts = raw.split("-")
    molecular = (parts[0] or "").strip()
    second_identifier = (parts[1] or "").strip() if len(parts) > 1 else ""
    # Required export convention: insert a dash after the first 2 characters.
    if molecular and len(molecular) > 2 and molecular[2] != "-":
        molecular = f"{molecular[:2]}-{molecular[2:]}"
    return molecular, second_identifier


def _tracker_skip_sample(sample_name: str) -> bool:
    name = (sample_name or "").strip().lower()
    if not name:
        return False
    # Control samples often carry assay labels directly in the sample name.
    return ("rmh200solid" in name) or ("haemonc" in name)


def _tracker_first_check_assigned_to(target_bed: str, is_technical: bool, vpanel: str) -> str:
    assigned = ""
    bed = (target_bed or "").strip().lower()
    vp = (vpanel or "").strip().lower()

    # Lowest priority rules first; later checks intentionally override earlier.
    if "haemonc" in bed:
        assigned = "1"
    elif "rmh200solid" in bed:
        assigned = "2"

    if is_technical:
        assigned = "3"

    if "rmh200solidhrd" in vp:
        assigned = "4"

    return assigned


def _build_pool_tracker_records(db: Session, pool_id: int) -> tuple[list[str], list[dict[str, str]]]:
    settings = get_settings()
    headers = _tracker_template_headers(settings)
    # Keep all columns from the template; fill only the requested subset.
    rows = db.execute(
        text(
            """
            SELECT
                s.ngs_sample_name,
                s.target_bed,
                s.external,
                s.tumour_content,
                s.min_freq,
                s.vpanel,
                s.metadata,
                p.run_folder_id,
                q.qc_outcome::text AS qc_outcome,
                q.notes AS qc_notes
            FROM mdx.samples s
            JOIN mdx.pools p ON p.id = s.pool_id
            LEFT JOIN LATERAL (
                SELECT qe.qc_outcome, qe.notes
                FROM mdx.qc_events qe
                WHERE qe.sample_id = s.id
                ORDER BY qe.qc_at DESC
                LIMIT 1
            ) q ON TRUE
            WHERE s.pool_id = :pid
            ORDER BY s.id
            """
        ),
        {"pid": pool_id},
    ).mappings().all()

    records: list[dict[str, str]] = []
    for r in rows:
        md = r.get("metadata") or {}
        if not isinstance(md, dict):
            md = {}
        sid = str(r.get("ngs_sample_name") or "").strip()
        if _tracker_skip_sample(sid):
            continue
        molecular_number, second_identifier = _tracker_ids_from_sample_name(sid)
        qc_outcome = (r.get("qc_outcome") or "").strip().lower()
        qc_notes = (r.get("qc_notes") or "").strip()
        first_check_assigned = _tracker_first_check_assigned_to(
            str(r.get("target_bed") or ""),
            bool(r.get("external")),
            str(r.get("vpanel") or ""),
        )

        rec = {h: "" for h in headers}
        rec["Molecular number"] = molecular_number
        rec["2nd Identifier"] = second_identifier
        rec["MD DNA Qubit concentration"] = _first_non_empty(
            md,
            [
                "md_dna_qubit_concentration",
                "md_dna_qubit_conc",
                "dna_qubit_concentration",
                "qubit_concentration",
            ],
        )
        rec["Date received"] = _first_non_empty(
            md,
            [
                "date_received",
                "received_date",
                "dateReceived",
            ],
        )
        rec["Date Reported"] = _first_non_empty(
            md,
            [
                "date_reported",
                "reported_date",
                "dateReported",
            ],
        )
        rec["Tumour Content"] = "" if r.get("tumour_content") is None else str(r.get("tumour_content"))
        rec["Min Allele Frequency"] = "" if r.get("min_freq") is None else str(r.get("min_freq"))
        rec["Panel"] = str(r.get("vpanel") or "").strip()
        rec["1st Check Assigned To"] = first_check_assigned
        rec["SNP assay run ID"] = str(r.get("run_folder_id") or "").strip()
        rec["PanCancer Run ID (if applicable)"] = ""
        rec["Comment"] = qc_notes if qc_outcome == "fail" else ""
        records.append(rec)

    return headers, records


def _generate_pool_tracker_xlsx(db: Session, pool_id: int, pool_code: str) -> Path:
    # Local import keeps startup light and avoids hard dependency for non-tracker paths.
    from openpyxl import Workbook
    from openpyxl.utils import get_column_letter

    settings = get_settings()
    out_dir = Path(settings.report_formatter_root.rstrip("/")) / "001.reports" / str(pool_code)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{pool_code}.tracker.xlsx"
    headers, records = _build_pool_tracker_records(db, pool_id)

    wb = Workbook()
    ws = wb.active
    ws.title = "Tracker"
    ws.append(headers)
    for rec in records:
        ws.append([rec.get(h, "") for h in headers])

    # Insert formula for TAT column:
    # =IF(ISBLANK(M2),ABS(DAYS(L2,TODAY())),ABS(DAYS(L2,M2)))
    lower_idx = {str(h).strip().lower(): i + 1 for i, h in enumerate(headers)}
    received_col = lower_idx.get("date received")
    reported_col = lower_idx.get("date reported")
    tat_col = lower_idx.get("tat")
    if received_col and reported_col and tat_col:
        rc = get_column_letter(received_col)
        mc = get_column_letter(reported_col)
        tc = get_column_letter(tat_col)
        for row_idx in range(2, ws.max_row + 1):
            ws[f"{tc}{row_idx}"] = f"=IF(ISBLANK({mc}{row_idx}),ABS(DAYS({rc}{row_idx},TODAY())),ABS(DAYS({rc}{row_idx},{mc}{row_idx})))"

    wb.save(out_path)
    return out_path


@router.get("/")
def home(
    request: Request,
    user = Depends(require_auth),
    db: Session = Depends(get_db),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    q: str = Query("", alias="q"),
    sort: str = Query("last"),
    dir: str = Query("asc"),
):
    # Landing page: show pools summary with run folder and basic counts
    # Teaching note:
    # - Keep the homepage light; detailed run stats are available on pool page dropdown.
    # - Paginate the landing list so the homepage stays responsive as the pool
    #   count grows.
    sql = """
        SELECT
          p.id,
          p.pool_code,
          p.name,
          p.status,
          p.pipeline,
          p.run_folder_id,
          COALESCE(v.sample_count, 0) AS sample_count,
          v.last_run_at
        FROM mdx.pools p
        LEFT JOIN mdx.v_pool_summary v ON v.id = p.id
        ORDER BY v.last_run_at ASC NULLS LAST, p.pool_code ASC
    """
    rows = db.execute(text(sql)).mappings().all()
    all_pools = [dict(r) for r in rows]
    pool_id_by_code = {
        str(pool.get("pool_code") or ""): str(pool.get("id") or "")
        for pool in all_pools
        if pool.get("pool_code") and pool.get("id")
    }
    all_trenda_rows = _load_trenda_rows_for_ui(db)
    trenda_by_pool: dict[str, list[dict]] = {}
    for row in all_trenda_rows:
        pool_code = str(row.get("pool_id") or "").strip()
        if pool_code:
            trenda_by_pool.setdefault(pool_code, []).append(row)

    search_query = (q or "").strip()
    if search_query:
        all_pools = [
            pool
            for pool in all_pools
            if _home_matches_query(pool, trenda_by_pool.get(str(pool.get("pool_code") or ""), []), search_query)
        ]
    trenda_rows = all_trenda_rows

    sort_key = (sort or "last").strip().lower()
    if sort_key not in {"pool", "status", "pipeline", "run", "samples", "last"}:
        sort_key = "last"
    sort_dir = "desc" if (dir or "").strip().lower() == "desc" else "asc"

    def _pool_sort_value(pool: dict):
        if sort_key == "pool":
            return str(pool.get("pool_code") or "").lower()
        if sort_key == "status":
            return str(pool.get("status") or "").lower()
        if sort_key == "pipeline":
            return str(pool.get("pipeline") or "").lower()
        if sort_key == "run":
            return str(pool.get("run_folder_id") or "").lower()
        if sort_key == "samples":
            try:
                return int(pool.get("sample_count") or 0)
            except Exception:
                return 0
        return pool.get("last_run_at")

    non_null_pools = [pool for pool in all_pools if _pool_sort_value(pool) not in (None, "")]
    null_pools = [pool for pool in all_pools if _pool_sort_value(pool) in (None, "")]
    non_null_pools.sort(
        key=lambda pool: (_pool_sort_value(pool), str(pool.get("pool_code") or "").lower()),
        reverse=sort_dir == "desc",
    )
    null_pools.sort(key=lambda pool: str(pool.get("pool_code") or "").lower())
    all_pools = non_null_pools + null_pools

    total_pools = len(all_pools)
    total_pages = max(1, math.ceil(total_pools / page_size) if total_pools else 1)
    page = min(page, total_pages)
    offset = (page - 1) * page_size
    pools = all_pools[offset:offset + page_size]
    latest_trenda = _latest_trenda_by_pool(trenda_rows)
    lj_stats_by_machine = _build_trenda_lj_stats_by_machine(trenda_rows)
    for p in pools:
        p["trend"] = latest_trenda.get(str(p.get("pool_code") or ""))
        if p["trend"]:
            machine = str(p["trend"].get("machine") or "Unknown").strip() or "Unknown"
            p["overall_performance"] = _calculate_trenda_overall_performance(
                p["trend"],
                lj_stats_by_machine.get(machine, {}),
            )
        else:
            p["overall_performance"] = {
                "label": "No data",
                "cls": "lj-nd",
                "title": "No TrendA row available for this pool.",
            }

    def _page_url(target_page: int) -> str:
        params: list[tuple[str, str]] = [
            (k, v)
            for k, v in request.query_params.multi_items()
            if k not in {"page", "page_size"}
        ]
        params.append(("page", str(target_page)))
        params.append(("page_size", str(page_size)))
        return f"{request.url_for('home')}?{urlencode(params, doseq=True)}"

    start_item = offset + 1 if pools else 0
    end_item = offset + len(pools)
    pagination = {
        "page": page,
        "page_size": page_size,
        "total_pools": total_pools,
        "total_pages": total_pages,
        "start_item": start_item,
        "end_item": end_item,
        "has_prev": page > 1,
        "has_next": page < total_pages,
        "prev_url": _page_url(page - 1) if page > 1 else None,
        "next_url": _page_url(page + 1) if page < total_pages else None,
        "sort_key": sort_key,
        "sort_dir": sort_dir,
    }

    # Load Virtual Panels (vpanels) for management tab
    try:
        # Variant panel search: filter by exact gene symbols using AND semantics.
        # Teaching note:
        # - If the user types "BRCA1,TP53", the result should contain both genes.
        # - We normalize tokens once and then add one EXISTS clause per gene.
        vp_gene_query = (request.query_params.get("vp_genes") or "").strip()
        filters = []
        params: dict[str, object] = {}
        if vp_gene_query:
            gene_filters, gene_params = _build_vpanel_gene_filters(vp_gene_query)
            filters.extend(gene_filters)
            params.update(gene_params)
        where_sql = (" WHERE " + " AND ".join(filters)) if filters else ""
        vp_rows = db.execute(
            text(
                f"""
                SELECT v.id, v.name AS name, v.version, v.vaf, v.active,
                        COALESCE(cardinality(v.genes), 0) AS gene_count,
                        v.panel_label,
                        v.panel_base,
                        v.allowed_panels,
                        v.genes,
                        v.updated_at
                FROM mdx.vpanels v
                {where_sql}
                ORDER BY v.active DESC, v.name, v.version, v.panel_base
                LIMIT 200
                """
            ),
            params,
        ).mappings().all()
        vpanels = [dict(r) for r in vp_rows]
    except Exception:
        # If tables not yet created (older DB), degrade gracefully
        vpanels = []
    # Build allowed panel choices for Virtual Panel creation.
    # Teaching note: only versioned options are allowed to pin a reference build.
    allowed_panel_choices: list[dict[str, str]] = []
    try:
        rows = db.execute(
            text(
                """
                SELECT name, version
                FROM mdx.vpanels
                WHERE lower(name) LIKE '%rmh200%'
                   OR lower(name) LIKE '%haemonc%'
                   OR lower(name) LIKE '%galeashereditary%'
                ORDER BY name, version
                """
            )
        ).mappings().all()
    except Exception:
        rows = []
    seen_vals = {c["value"] for c in allowed_panel_choices}
    for r in rows:
        nm = (r.get("name") or "").strip()
        ver = (r.get("version") or "").strip()
        if not nm or not ver:
            continue
        label = f"{nm}v{ver}"
        parsed = parse_allowed_panel_label(label)
        if not parsed:
            continue
        if label not in seen_vals:
            allowed_panel_choices.append({"value": label, "label": f"{nm} v{ver}"})
            seen_vals.add(label)

    # Ensure CSRF for upload form on this page
    csrf_token = ensure_csrf_cookie(request)
    msg = request.query_params.get("msg")
    mcodes_notice = None
    try:
        mcodes_failed = int(request.query_params.get("mcodes_failed") or "0")
        mcodes_checked = int(request.query_params.get("mcodes_checked") or "0")
        if msg == "uploaded" and mcodes_checked > 0 and mcodes_failed > 0:
            mcodes_notice = f"{mcodes_failed}/{mcodes_checked} samples failed m-codes lookup and were set to 0|Any."
    except Exception:
        mcodes_notice = None
    resp = templates.TemplateResponse(request, "home.html", {
            "request": request,
            "user": user,
            "pools": pools,
            "trenda_rows": trenda_rows,
            "trenda_metrics": TRENDA_HOME_METRICS,
            "vpanels": vpanels,
            "allowed_panel_choices": allowed_panel_choices,
            "vp_gene_query": (request.query_params.get("vp_genes") or ""),
            "pool_search_query": search_query,
            "pool_id_by_code": pool_id_by_code,
            "csrf_token": csrf_token,
            "message": msg,
            "mcodes_notice": mcodes_notice,
            "pagination": pagination,
        },
    )
    resp.headers["Cache-Control"] = "no-store"
    resp.set_cookie(CSRF_COOKIE_NAME, csrf_token, httponly=False, samesite="Lax")
    return resp


@router.post("/pools/generate")
def generate_pool(
    request: Request,
    csrf_token: str | None = Form(None),
    db: Session = Depends(get_db),
    user = Depends(require_auth),
):
    """
    Generate a new Pool using the convention: 'Pool_' + YYYY + a 4-digit sequential suffix.

    Teaching note:
    - We derive the numeric suffix from an atomic per-year counter in mdx.pool_counters.
    - We keep pool fields minimal/blank so later samplesheet upload can fill details.
    - CSRF is required for this unsafe POST action.
    """
    # CSRF validation
    cookie_token = request.cookies.get(CSRF_COOKIE_NAME)
    header_token = request.headers.get("X-CSRF-Token")
    candidate = header_token or csrf_token
    if not cookie_token or not candidate or cookie_token != candidate:
        from fastapi import HTTPException
        raise HTTPException(status_code=403, detail="CSRF validation failed")

    # Compute current year and next suffix via atomic counter
    from datetime import datetime as _dt
    year = _dt.utcnow().year
    # Atomic upsert to increment the counter for this year and return the next suffix
    next_suffix = db.execute(
        text(
            """
            INSERT INTO mdx.pool_counters (year, last_suffix)
            VALUES (:y, 0)
            ON CONFLICT (year)
            DO UPDATE SET last_suffix = mdx.pool_counters.last_suffix + 1
            RETURNING last_suffix
            """
        ),
        {"y": int(year)},
    ).scalar_one()
    code = f"Pool_{year}{int(next_suffix):04d}"

    pool_id = db.execute(
        text("INSERT INTO mdx.pools (pool_code, name) VALUES (:c, :n) RETURNING id"),
        {"c": code, "n": code},
    ).scalar_one()

    # Audit: record generation
    det = _json.dumps({"pool_code": code, "by": (user.get("email") or "user")})
    try:
        db.execute(
            text("INSERT INTO mdx.audit_logs (user_id, entity_type, entity_id, action, details) VALUES (:uid, 'pool', :pid, 'generate_pool', CAST(:det AS jsonb))"),
            {"uid": user.get("id"), "pid": pool_id, "det": det},
        )
    except Exception:
        # Non-fatal
        pass
    db.commit()

    # Redirect back to home; show a success message
    from fastapi.responses import RedirectResponse
    return RedirectResponse(url=f"{request.url_for('home')}?msg=pool_generated&pool_code={code}", status_code=303)


@router.post("/vpanels")
def create_vpanel(
    request: Request,
    name: str | None = Form(None),
    vaf: str = Form(...),
    genes: str = Form(...),  # comma/newline separated
    active: str | None = Form("1"),
    allowed_panels: list[str] | None = Form(None),
    csrf_token: str | None = Form(None),
    db: Session = Depends(get_db),
    user = Depends(require_auth),
):
    # CSRF validation
    cookie_token = request.cookies.get(CSRF_COOKIE_NAME)
    header_token = request.headers.get("X-CSRF-Token")
    candidate = header_token or csrf_token
    if not cookie_token or not candidate or cookie_token != candidate:
        from fastapi import HTTPException
        raise HTTPException(status_code=403, detail="CSRF validation failed")

    # Normalize inputs
    raw_name = (name or "").strip() or None

    # Parse VAF (0..1)
    try:
        vaf_f = float((vaf or "").strip())
    except Exception:
        from fastapi import HTTPException
        raise HTTPException(status_code=400, detail="Invalid VAF value")
    if not (0.0 <= vaf_f <= 1.0):
        from fastapi import HTTPException
        raise HTTPException(status_code=400, detail="VAF must be between 0 and 1")

    # Parse active
    active_b = True if str(active or "1").strip() in ("1", "true", "True", "on", "yes") else False

    # Parse genes list: accept comma or newline; uppercase, dedupe, simple validation
    import re
    raw = (genes or "")
    parts = re.split(r"[\s,]+", raw)
    gene_list = []
    seen = set()
    for g in parts:
        gg = g.strip().upper()
        if not gg:
            continue
        # Basic allowed pattern
        if not re.fullmatch(r"[A-Z0-9_.-]+", gg):
            continue
        if gg not in seen:
            seen.add(gg)
            gene_list.append(gg)
    if not gene_list:
        from fastapi import HTTPException
        raise HTTPException(status_code=400, detail="At least one gene is required")

    # Normalize associated panel values (version required).
    ap_norm: list[str] = []
    invalid_allowed: list[str] = []
    if allowed_panels:
        for ap in allowed_panels:
            canon = canonical_allowed_panel_label_versioned(ap)
            if not canon:
                invalid_allowed.append(str(ap))
                continue
            if canon not in ap_norm:
                ap_norm.append(canon)

    # Ensure every gene is present in the corresponding master panel, pinned by version.
    if ap_norm or invalid_allowed:
        missing_msgs: list[str] = []
        if invalid_allowed:
            missing_msgs.append(f"invalid allowed_panels entry (version required): {', '.join(invalid_allowed)}")
        for label in ap_norm:
            parsed = parse_allowed_panel_label(label)
            if not parsed:
                missing_msgs.append(f"{label}: invalid label")
                continue
            if not parsed.version:
                missing_msgs.append(f"{label}: version required")
                continue
            rows = db.execute(
                text(
                    """
                    SELECT version, genes, panel_label
                    FROM mdx.vpanels
                    WHERE name = :n
                      AND version = :v
                      AND panel_label = :panel_label
                    LIMIT 1
                    """
                ),
                {"n": parsed.base, "v": parsed.version, "panel_label": label},
            ).mappings().all()
            if not rows:
                missing_msgs.append(f"{label}: no master panel found (exact label+version required)")
                continue

            matched = False
            for r in rows:
                canon_genes = set((r.get("genes") or []))
                canon_genes = {str(g).strip().upper() for g in canon_genes if g}
                missing = [g for g in gene_list if g not in canon_genes]
                if not missing:
                    matched = True
                    break
            if not matched:
                missing_msgs.append(
                    f"{label}: missing {', '.join(missing[:10])}{'...' if len(missing)>10 else ''}"
                )
        if missing_msgs:
            # Re-render home with descriptive error and keep Virtual Panels tab selected
            pools = []
            try:
                rows = db.execute(text("SELECT id, pool_code, name, status, pipeline, run_folder_id FROM mdx.pools ORDER BY pool_code LIMIT 50")).mappings().all()
                pools = [dict(r) for r in rows]
            except Exception:
                pools = []
            csrf = ensure_csrf_cookie(request)
            resp = templates.TemplateResponse(request, "home.html", {
                    "request": request,
                    "user": user,
                    "pools": pools,
                    "csrf_token": csrf,
                    "message": None,
                    "error_popup": "Virtual Panel not created: gene(s) not in associated panel(s):\n" + "\n".join(missing_msgs),
                    "select_tab": "vpanels",
                },
            )
            from ..security.csrf import CSRF_COOKIE_NAME as _CN
            resp.set_cookie(_CN, csrf, httponly=False, samesite="Lax")
            return resp

    # Determine base name and version
    import re as _re
    base_name = raw_name or ""
    version = None
    m = _re.search(r"(?i)\s*v\s*([0-9]+(?:\.[0-9]+)?)\s*$", base_name or "")
    if m:
        version = m.group(1)
        base_name = _re.sub(r"(?i)\s*v\s*[0-9]+(?:\.[0-9]+)?\s*$", "", base_name).strip()
    if not version and base_name:
        vers = [r[0] for r in db.execute(text("SELECT version FROM mdx.vpanels WHERE name=:n"), {"n": base_name}).all()]
        if vers:
            def _to_major(v: str) -> int:
                try:
                    return int(float(v))
                except Exception:
                    return 0
            max_major = max([_to_major(v[0] if isinstance(v, (list, tuple)) else v) for v in vers])
            version = f"{max_major + 1}.0"
        else:
            version = "1.0"
    version = version or "1.0"

    if not ap_norm:
        from fastapi import HTTPException
        raise HTTPException(status_code=400, detail="Select at least one associated panel")

    created_entries: list[dict[str, object]] = []
    for panel_label in ap_norm:
        panel_base = base_from_allowed_panel_label(panel_label) or ""
        vp_id = db.execute(
            text(
                """
                INSERT INTO mdx.vpanels (name, version, panel_label, panel_base, vaf, active, genes, allowed_panels)
                VALUES (:name, :version, :panel_label, :panel_base, :vaf, :active, :genes, :allowed_panels)
                RETURNING id
                """
            ),
            {
                "name": base_name,
                "version": version,
                "panel_label": panel_label,
                "panel_base": panel_base,
                "vaf": vaf_f,
                "active": active_b,
                "genes": gene_list,
                "allowed_panels": [panel_label],
            },
        ).scalar_one()
        created_entries.append({"id": vp_id, "panel_label": panel_label, "panel_base": panel_base})

    # Audit
    import json as _json
    det = _json.dumps({
        "name": base_name,
        "version": version,
        "vaf": vaf_f,
        "active": active_b,
        "genes": gene_list,
        "created_entries": created_entries,
    })
    for entry in created_entries:
        db.execute(
            text(
                "INSERT INTO mdx.audit_logs (user_id, entity_type, entity_id, action, details) VALUES (:uid, 'panel', :eid, 'create_vpanel', CAST(:det AS jsonb))"
            ),
            {"uid": user.get("id"), "eid": int(entry["id"]), "det": det},
        )
    db.commit()

    from fastapi.responses import RedirectResponse
    return RedirectResponse(url=f"{request.url_for('home')}?msg=vpanel_created&select_tab=vpanels", status_code=303)


@router.post("/vpanels/vaf")
def update_vpanel_vaf(
    request: Request,
    vpanel_id: int = Form(...),
    vaf: str = Form(...),
    csrf_token: str | None = Form(None),
    db: Session = Depends(get_db),
    user = Depends(require_auth),
):
    # CSRF validation
    cookie_token = request.cookies.get(CSRF_COOKIE_NAME)
    header_token = request.headers.get("X-CSRF-Token")
    candidate = header_token or csrf_token
    if not cookie_token or not candidate or cookie_token != candidate:
        from fastapi import HTTPException
        raise HTTPException(status_code=403, detail="CSRF validation failed")

    # Parse and validate VAF (0..1)
    try:
        vaf_f = float((vaf or "").strip())
    except Exception:
        from fastapi import HTTPException
        raise HTTPException(status_code=400, detail="Invalid VAF value")
    if not (0.0 <= vaf_f <= 1.0):
        from fastapi import HTTPException
        raise HTTPException(status_code=400, detail="VAF must be between 0 and 1")

    cur = db.execute(
        text("SELECT id, name, version, vaf FROM mdx.vpanels WHERE id=:id"),
        {"id": int(vpanel_id)},
    ).mappings().first()
    if not cur:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="Virtual Panel not found")

    old_vaf = cur.get("vaf")
    # Decimal can come back from SQLAlchemy; normalize for JSON audit payload.
    if old_vaf is not None:
        try:
            old_vaf = float(old_vaf)
        except Exception:
            old_vaf = str(old_vaf)
    db.execute(
        text("UPDATE mdx.vpanels SET vaf=:v WHERE id=:id"),
        {"v": vaf_f, "id": int(vpanel_id)},
    )

    # Audit
    import json as _json
    det = _json.dumps(
        {
            "name": cur.get("name"),
            "version": cur.get("version"),
            "from_vaf": old_vaf,
            "to_vaf": vaf_f,
        }
    )
    db.execute(
        text(
            "INSERT INTO mdx.audit_logs (user_id, entity_type, entity_id, action, details) "
            "VALUES (:uid, 'panel', :eid, 'update_vpanel_vaf', CAST(:det AS jsonb))"
        ),
        {"uid": user.get("id"), "eid": int(vpanel_id), "det": det},
    )
    db.commit()

    from fastapi.responses import RedirectResponse
    return RedirectResponse(url=f"{request.url_for('home')}?msg=vpanel_vaf_updated&select_tab=vpanels", status_code=303)


@router.get("/pools/{pool_id}")
def pool_detail(pool_id: int, request: Request, user = Depends(require_auth), db: Session = Depends(get_db)):
    # Fetch pool metadata
    pool_row = db.execute(
        text("SELECT id, pool_code, name, status, pipeline, run_folder_id FROM pools WHERE id = :pid"),
        {"pid": pool_id},
    ).mappings().first()
    if not pool_row:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="Pool not found")

    # Sorting: whitelist fields to avoid SQL injection
    qp = request.query_params
    sort_key = (qp.get("sort") or "updated_at").lower()
    sort_dir = (qp.get("dir") or "asc").lower()
    if sort_dir not in ("asc", "desc"):
        sort_dir = "asc"
    sortable = {
        "sample_id": "s.sample_id",
        "molecular_sample_id": "s.molecular_sample_id",
        "ngs_sample_name": "s.ngs_sample_name",
        "origin": "s.external",
        "status": "s.status",
        "tumour_content": "s.tumour_content",
        "vpanel": "COALESCE(s.vpanel,'')",
        "updated_at": "s.updated_at",
        "qc_outcome": "qc_outcome",
    }
    order_expr = sortable.get(sort_key, "s.updated_at")
    order_sql = f"{order_expr} {sort_dir}"

    # Fetch samples for this pool with latest QC outcome via lateral join
    sql = f"""
        SELECT
          s.pool_id,
          s.sample_id,
          s.molecular_sample_id,
          s.ngs_sample_name,
          s.sample_name_t,
          s.sample_name_n,
          s.external,
          s.status,
          s.tumour_type,
          s.target_bed,
          s.tumour_content,
          COALESCE(q.qc_outcome::text, 'pass') AS qc_outcome,
          COALESCE(s.vpanel, s.target_bed) AS vpanel,
          s.vpanel_id,
          s.updated_at
        FROM v_pool_samples s
        LEFT JOIN LATERAL (
          SELECT qc_outcome
          FROM mdx.qc_events qe
          WHERE qe.sample_id = s.sample_id
          ORDER BY qc_at DESC
          LIMIT 1
        ) q ON TRUE
        WHERE s.pool_id = :pid
        ORDER BY {order_sql}
        LIMIT 200
    """
    rows = db.execute(text(sql), {"pid": pool_id})
    samples = [dict(r._mapping) for r in rows]

    # Load processing audits for this pool to annotate genelist/report status.
    # We merge across multiple runs so a single-sample rerun does not hide
    # statuses from previously processed samples.
    proc_status = _load_proc_status_for_pool(db, pool_id)

    # Enrich processing status rows with sample ids and action URLs so the
    # Processing Status modal can re-run or download from the same table.
    try:
        sample_by_label = {}
        for s in samples:
            lbl = _pick_sample_display_id(s)
            if lbl:
                sample_by_label[str(lbl)] = s
        for sid, st in proc_status.items():
            srow = sample_by_label.get(str(sid))
            if not srow:
                continue
            st["sample_pk"] = srow.get("sample_id")
            st["sample_hint"] = sid
            try:
                st["rerun_url"] = str(
                    request.url_for(
                        "rerun_sample_report",
                        pool_id=pool_id,
                        sample_id=int(srow.get("sample_id")),
                    )
                )
                st["download_url"] = str(
                    request.url_for(
                        "download_latest_sample_report",
                        pool_id=pool_id,
                        sample_id=int(srow.get("sample_id")),
                    )
                )
            except Exception:
                st["rerun_url"] = None
                st["download_url"] = None
    except Exception:
        pass

    # Load latest germline import status (plan/result/failed/summary)
    germline_status: dict | None = None
    try:
        ga = db.execute(
            text(
                """
                SELECT action, details
                FROM mdx.audit_logs
                WHERE entity_type='pool' AND entity_id=:pid
                  AND action IN ('germline_import_start','germline_import_plan','germline_import_result','germline_import_failed_trial_lookup','germline_import_dry_run','germline_import_summary')
                ORDER BY (action = 'germline_import_summary') DESC, created_at DESC
                LIMIT 1
                """
            ),
            {"pid": pool_id},
        ).mappings().first()
        if ga:
            det = ga.get("details")
            if not isinstance(det, dict):
                import json as _j
                det = _j.loads(det)
            # Keep DB audit action authoritative for template branching.
            # Some details payloads also contain an "action" key (e.g. *_import_submit),
            # which should not override the row action selected above.
            _det = dict(det or {})
            detail_action = _det.pop("action", None)
            germline_status = {"action": ga.get("action"), **_det}
            if detail_action:
                germline_status["detail_action"] = detail_action
    except Exception:
        germline_status = None

    # Load latest somatic import status (plan/result/failed/summary)
    somatic_status: dict | None = None
    try:
        sa = db.execute(
            text(
                """
                SELECT action, details
                FROM mdx.audit_logs
                WHERE entity_type='pool' AND entity_id=:pid
                  AND action IN ('somatic_import_start','somatic_import_plan','somatic_import_result','somatic_import_failed_trial_lookup','somatic_import_dry_run','somatic_import_summary')
                ORDER BY (action = 'somatic_import_summary') DESC, created_at DESC
                LIMIT 1
                """
            ),
            {"pid": pool_id},
        ).mappings().first()
        if sa:
            det = sa.get("details")
            if not isinstance(det, dict):
                import json as _j
                det = _j.loads(det)
            # Keep DB audit action authoritative for template branching.
            # Some details payloads also contain an "action" key (e.g. *_import_submit),
            # which should not override the row action selected above.
            _det = dict(det or {})
            detail_action = _det.pop("action", None)
            somatic_status = {"action": sa.get("action"), **_det}
            if detail_action:
                somatic_status["detail_action"] = detail_action
    except Exception:
        somatic_status = None

    # Active virtual panel options for inline pool-table editing.
    vp_rows = db.execute(
        text(
            "SELECT id, name, version, panel_base FROM mdx.vpanels WHERE active = TRUE ORDER BY name, version, panel_base"
        )
    ).mappings().all()
    vp_list = [dict(r) for r in vp_rows]
    vp_allowed_map = {}
    for r in vp_rows:
        panel_base = (r.get("panel_base") or "").strip()
        vp_allowed_map[int(r["id"])] = [panel_base] if panel_base else []

    # InterOp run summary for this pool's canonical run folder (if any)
    run_summary = None
    run_lanes: list[dict] | None = None
    rf = pool_row.get("run_folder_id") if pool_row else None
    if rf:
        rs = db.execute(
            text(
                """
                SELECT run_folder, cluster_count_pf, error_rate, first_cycle_intensity,
                       percent_aligned, percent_gt_q30, percent_occupied, projected_yield_g,
                       reads, reads_pf, yield_g, reagent_kit, extras, created_at
                FROM mdx.interop_run_summary
                WHERE run_folder = :rf
                ORDER BY created_at DESC
                LIMIT 1
                """
            ),
            {"rf": rf},
        ).mappings().first()
        if rs:
            run_summary = dict(rs)
            rs_extras = run_summary.get("extras")
            if not isinstance(rs_extras, dict):
                try:
                    rs_extras = _json.loads(rs_extras) if rs_extras else {}
                except Exception:
                    rs_extras = {}
            run_summary["extras"] = rs_extras
            run_summary["reagent_kit"] = run_summary.get("reagent_kit") or rs_extras.get("reagent_kit") or rs_extras.get("Reagent Kit")
            pf_percent = rs_extras.get("percent_pf")
            if pf_percent is None:
                try:
                    reads = float(run_summary.get("reads")) if run_summary.get("reads") is not None else None
                    reads_pf = float(run_summary.get("reads_pf")) if run_summary.get("reads_pf") is not None else None
                    if reads is not None and reads_pf is not None and reads > 0:
                        pf_percent = (reads_pf / reads) * 100.0
                except Exception:
                    pf_percent = None
            run_summary["pf_percent"] = pf_percent
            run_summary["percent_occupied_lower_limit"] = rs_extras.get("percent_occupied_lower_limit")
            run_summary["percent_occupied_upper_limit"] = rs_extras.get("percent_occupied_upper_limit")
        # Lane-level metrics for the run folder (ordered by lane)
        lr = db.execute(
            text(
                """
                SELECT lane,
                       percent_gt_q30,
                       percent_aligned,
                       error_rate,
                       percent_occupied,
                       reads_pf,
                       reads,
                       yield_g,
                       first_cycle_intensity,
                       cluster_count_pf,
                       projected_yield_g,
                       extras,
                       created_at
                FROM mdx.interop_lane_metrics
                WHERE run_folder = :rf
                ORDER BY lane ASC
                """
            ),
            {"rf": rf},
        ).mappings().all()
        run_lanes = [dict(x) for x in lr] if lr else []
        for ln in run_lanes:
            ln_extras = ln.get("extras")
            if not isinstance(ln_extras, dict):
                try:
                    ln_extras = _json.loads(ln_extras) if ln_extras else {}
                except Exception:
                    ln_extras = {}
            ln["extras"] = ln_extras
            pf_percent = ln_extras.get("percent_pf")
            if pf_percent is None:
                try:
                    reads = float(ln.get("reads")) if ln.get("reads") is not None else None
                    reads_pf = float(ln.get("reads_pf")) if ln.get("reads_pf") is not None else None
                    if reads is not None and reads_pf is not None and reads > 0:
                        pf_percent = (reads_pf / reads) * 100.0
                except Exception:
                    pf_percent = None
            ln["pf_percent"] = pf_percent
            ln["percent_occupied_lower_limit"] = ln_extras.get("percent_occupied_lower_limit")
            ln["percent_occupied_upper_limit"] = ln_extras.get("percent_occupied_upper_limit")
            # Backward-compatible fallback for older imports where limits were not stored.
            if ln["percent_occupied_lower_limit"] is None and ln.get("percent_occupied") is not None:
                ln["percent_occupied_lower_limit"] = ln.get("percent_occupied")
            if ln["percent_occupied_upper_limit"] is None and ln.get("percent_occupied") is not None:
                ln["percent_occupied_upper_limit"] = ln.get("percent_occupied")
        # Summary fallbacks from lane values when run-level extras are missing.
        if run_summary and run_lanes:
            try:
                occ_vals = [
                    float(ln.get("percent_occupied"))
                    for ln in run_lanes
                    if ln.get("percent_occupied") is not None
                ]
                if occ_vals:
                    if run_summary.get("percent_occupied_lower_limit") is None:
                        run_summary["percent_occupied_lower_limit"] = min(occ_vals)
                    if run_summary.get("percent_occupied_upper_limit") is None:
                        run_summary["percent_occupied_upper_limit"] = max(occ_vals)
            except Exception:
                pass

    # MultiQC report (if present on disk)
    multiqc_url: str | None = None
    ext_multiqc_url: str | None = None
    try:
        settings = get_settings()
        pool_code = pool_row.get("pool_code") if pool_row else None
        if pool_code:
            report_path = Path(settings.multiqc_root) / str(pool_code) / f"{pool_code}.multiqc.report.html"
            if report_path.exists():
                multiqc_url = str(request.url_for("pool_multiqc_report", pool_id=pool_id))
            # Always compute external viewer URL for completed pools
            base = (settings.external_multiqc_base_url or "").rstrip("/")
            if base:
                ext_multiqc_url = f"{base}/{pool_code}/Stats/MultiQC/{pool_code}.multiqc.report.html"
    except Exception:
        multiqc_url = None
        ext_multiqc_url = None

    tracker_xlsx_url: str | None = None
    try:
        settings = get_settings()
        pool_code = str(pool_row.get("pool_code") or "")
        pool_status = str(pool_row.get("status") or "").strip().lower()
        if pool_code and pool_status in {"completed", "processed"}:
            # The download route will generate a missing tracker on demand so
            # operators can export it before or after the pool is marked processed.
            tracker_xlsx_url = str(request.url_for("download_pool_tracker_xlsx", pool_id=pool_id))
    except Exception:
        tracker_xlsx_url = None

    ok_reports_zip_url: str | None = None
    try:
        if proc_status:
            ok_reports_zip_url = str(request.url_for("download_pool_ok_reports_zip", pool_id=pool_id))
    except Exception:
        ok_reports_zip_url = None

    # Keep pool detail responsive: BRCA file parsing is loaded on-demand from
    # a dedicated endpoint when the modal is opened.
    brca_checks_enabled = str(pool_row.get("status") or "").strip().lower() in ("completed", "processed")
    all_trenda_rows = _load_trenda_rows_for_ui(db)
    pool_trenda_rows = _load_trenda_rows_for_ui(
        db,
        pool_code=str(pool_row.get("pool_code") or ""),
    )

    # Ensure CSRF cookie is available for inline forms on page
    csrf_token = ensure_csrf_cookie(request)
    # Optional message
    msg = request.query_params.get("msg")
    resp = templates.TemplateResponse(request, "pool_detail.html", {
            "request": request,
            "user": user,
            "pool": dict(pool_row),
            "samples": samples,
            "vp_list": vp_list,
            "vp_allowed_map": vp_allowed_map,
            "proc_status": proc_status,
            "run_summary": run_summary,
            "run_lanes": run_lanes,
            "all_trenda_rows": all_trenda_rows,
            "pool_trenda_rows": pool_trenda_rows,
            "trenda_metrics": TRENDA_HOME_METRICS,
            "multiqc_url": multiqc_url,
            "ext_multiqc_url": ext_multiqc_url,
            "tracker_xlsx_url": tracker_xlsx_url,
            "ok_reports_zip_url": ok_reports_zip_url,
            "brca_checks_enabled": brca_checks_enabled,
            "brca_checks_url": str(request.url_for("pool_brca_check_content", pool_id=pool_id)),
            "sort_key": sort_key,
            "sort_dir": sort_dir,
            "csrf_token": csrf_token,
            "message": msg,
        "germline_status": germline_status,
        "somatic_status": somatic_status,
        },
    )
    resp.headers["Cache-Control"] = "no-store"
    resp.set_cookie(CSRF_COOKIE_NAME, csrf_token, httponly=False, samesite="Lax")
    return resp


@router.get("/pools/{pool_id}/brca-check-content")
def pool_brca_check_content(pool_id: int, request: Request, user = Depends(require_auth), db: Session = Depends(get_db)):
    """Render BRCA check content lazily for the pool detail modal."""
    pool_row = db.execute(
        text("SELECT id, pool_code, name, status, pipeline, run_folder_id FROM pools WHERE id = :pid"),
        {"pid": pool_id},
    ).mappings().first()
    if not pool_row:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="Pool not found")

    brca_checks: list[dict] = []
    try:
        brca_checks = _load_pool_brca_checks(db, dict(pool_row))
    except Exception:
        brca_checks = []

    return templates.TemplateResponse(
        request,
        "_brca_check_content.html",
        {
            "request": request,
            "pool": dict(pool_row),
            "brca_checks": brca_checks,
        },
    )


@router.get("/pools/{pool_id}/multiqc")
def pool_multiqc_report(pool_id: int, user = Depends(require_auth), db: Session = Depends(get_db)):
    row = db.execute(text("SELECT pool_code FROM mdx.pools WHERE id=:pid"), {"pid": pool_id}).mappings().first()
    if not row:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="Pool not found")
    pool_code = row["pool_code"]
    settings = get_settings()
    report_path = Path(settings.multiqc_root) / str(pool_code) / f"{pool_code}.multiqc.report.html"
    if not report_path.exists():
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="MultiQC report not found for this pool")
    from fastapi.responses import FileResponse
    return FileResponse(str(report_path), media_type="text/html")


@router.get("/pools/{pool_id}/tracker-xlsx")
def download_pool_tracker_xlsx(pool_id: int, user = Depends(require_auth), db: Session = Depends(get_db)):
    row = db.execute(
        text("SELECT pool_code, status::text AS status FROM mdx.pools WHERE id=:pid"),
        {"pid": pool_id},
    ).mappings().first()
    if not row:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="Pool not found")

    pool_code = str(row["pool_code"])
    status = str(row.get("status") or "").strip().lower()
    if status not in {"completed", "processed"}:
        from fastapi import HTTPException
        raise HTTPException(status_code=409, detail="Tracker export is available after the pool is completed")

    settings = get_settings()
    xlsx_path = Path(settings.report_formatter_root.rstrip("/")) / "001.reports" / pool_code / f"{pool_code}.tracker.xlsx"
    if not xlsx_path.exists():
        # Allow a just-completed pool to export its tracker without a separate
        # process step. The generator is idempotent, so it is safe to call here.
        _generate_pool_tracker_xlsx(db, pool_id, pool_code)
    if not xlsx_path.exists():
        from fastapi import HTTPException
        raise HTTPException(status_code=500, detail="Tracker Excel file could not be generated")

    from fastapi.responses import FileResponse
    return FileResponse(
        str(xlsx_path),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename=f"{pool_code}_tracker.xlsx",
    )


@router.get("/pools/{pool_id}/reports-ok-zip")
def download_pool_ok_reports_zip(pool_id: int, user = Depends(require_auth), db: Session = Depends(get_db)):
    from fastapi import HTTPException
    from fastapi.responses import StreamingResponse

    pool_row = db.execute(
        text("SELECT id, pool_code FROM mdx.pools WHERE id=:pid"),
        {"pid": pool_id},
    ).mappings().first()
    if not pool_row:
        raise HTTPException(status_code=404, detail="Pool not found")

    pool_code = str(pool_row.get("pool_code") or "")
    if not pool_code:
        raise HTTPException(status_code=404, detail="Pool code not found")

    proc_status = _load_proc_status_for_pool(db, pool_id)
    if not proc_status:
        raise HTTPException(status_code=404, detail="No processing status found for this pool")

    sample_rows = db.execute(
        text(
            """
            SELECT s.id, s.molecular_sample_id, s.ngs_sample_name
            FROM mdx.samples s
            WHERE s.pool_id = :pid
            ORDER BY s.id
            """
        ),
        {"pid": pool_id},
    ).mappings().all()

    files_to_zip: list[tuple[str, Path]] = []
    seen_arc_names: set[str] = set()
    for s in sample_rows:
        sid_label = _pick_sample_display_id(dict(s))
        st = proc_status.get(sid_label)
        if not st or not st.get("report_ok"):
            continue
        fp = _find_latest_sample_report_file(pool_code, sid_label)
        if not fp or not fp.exists():
            continue
        # Keep all report PDFs in a single folder inside the archive:
        # <POOL_CODE>/<report.pdf>
        # If basenames collide, append a stable numeric suffix.
        base_name = fp.name
        arcname = f"{pool_code}/{base_name}"
        if arcname in seen_arc_names:
            stem = fp.stem
            suffix = fp.suffix
            n = 2
            while True:
                alt = f"{pool_code}/{stem}_{n}{suffix}"
                if alt not in seen_arc_names:
                    arcname = alt
                    break
                n += 1
        seen_arc_names.add(arcname)
        files_to_zip.append((arcname, fp))

    if not files_to_zip:
        raise HTTPException(status_code=404, detail="No OK report PDFs found for this pool")

    zip_buf = BytesIO()
    with zipfile.ZipFile(zip_buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for arcname, fp in files_to_zip:
            zf.write(fp, arcname=arcname)
    zip_buf.seek(0)

    det = _json.dumps(
        {
            "action": "tech_report_download_all_ok",
            "pool_code": pool_code,
            "count": len(files_to_zip),
            "files": [arcname for arcname, _ in files_to_zip][:100],
        }
    )
    db.execute(
        text(
            "INSERT INTO mdx.audit_logs (user_id, entity_type, entity_id, action, details) "
            "VALUES (:uid, 'pool', :pid, 'tech_report_download_all_ok', CAST(:det AS jsonb))"
        ),
        {"uid": user.get("id"), "pid": pool_id, "det": det},
    )
    db.commit()

    filename = f"{pool_code}_ok_reports.zip"
    headers = {"Content-Disposition": f'attachment; filename="{filename}"'}
    return StreamingResponse(zip_buf, media_type="application/zip", headers=headers)


@router.post("/pools/{pool_id}/samples/{sample_id}/rerun-report")
def rerun_sample_report(
    pool_id: int,
    sample_id: int,
    request: Request,
    csrf_token: str | None = Form(None),
    db: Session = Depends(get_db),
    user = Depends(require_auth),
    background_tasks: BackgroundTasks = None,
):
    cookie_token = request.cookies.get(CSRF_COOKIE_NAME)
    header_token = request.headers.get("X-CSRF-Token")
    candidate = header_token or csrf_token
    if not cookie_token or not candidate or cookie_token != candidate:
        from fastapi import HTTPException
        raise HTTPException(status_code=403, detail="CSRF validation failed")

    row = db.execute(
        text(
            """
            SELECT p.id AS pool_id,
                   p.pool_code,
                   p.status::text AS pool_status,
                   s.id AS sample_pk,
                   s.id AS sample_id,
                   s.molecular_sample_id,
                   s.ngs_sample_name,
                   s.external
            FROM mdx.pools p
            JOIN mdx.samples s ON s.pool_id = p.id
            WHERE p.id = :pid AND s.id = :sid
            """
        ),
        {"pid": pool_id, "sid": sample_id},
    ).mappings().first()
    if not row:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="Sample not found in this pool")

    pool_status = str(row.get("pool_status") or "").strip().lower()
    if pool_status not in {"completed", "processed"}:
        from fastapi import HTTPException
        raise HTTPException(status_code=409, detail="Rerun is available after pool completion")

    if not bool(row.get("external")):
        from fastapi import HTTPException
        raise HTTPException(status_code=409, detail="Only technical samples can be rerun")

    sample_hint = _pick_sample_display_id(dict(row))
    det = _json.dumps(
        {
            "action": "tech_reports_rerun_submit",
            "pool_code": row.get("pool_code"),
            "sample_id": sample_id,
            "sample_id_hint": sample_hint,
            "by": user.get("email") or "user",
        }
    )
    db.execute(
        text(
            "INSERT INTO mdx.audit_logs (user_id, entity_type, entity_id, action, details) "
            "VALUES (:uid, 'sample', :sid, 'tech_reports_rerun_submit', CAST(:det AS jsonb))"
        ),
        {"uid": user.get("id"), "sid": sample_id, "det": det},
    )
    db.commit()

    if background_tasks is not None:
        background_tasks.add_task(
            _run_generate_tech_reports_task,
            pool_id=pool_id,
            pool_code=str(row.get("pool_code") or ""),
            user_id=user.get("id"),
            sample_id_hint=sample_hint,
        )

    from fastapi.responses import RedirectResponse
    return RedirectResponse(
        url=f"{request.url_for('pool_detail', pool_id=pool_id)}?msg=report_rerun_submitted",
        status_code=303,
    )


@router.get("/pools/{pool_id}/samples/{sample_id}/report-latest")
def download_latest_sample_report(
    pool_id: int,
    sample_id: int,
    user = Depends(require_auth),
    db: Session = Depends(get_db),
):
    row = db.execute(
        text(
            """
            SELECT p.pool_code,
                   s.id AS sample_pk,
                   s.id AS sample_id,
                   s.molecular_sample_id,
                   s.ngs_sample_name
            FROM mdx.pools p
            JOIN mdx.samples s ON s.pool_id = p.id
            WHERE p.id = :pid AND s.id = :sid
            """
        ),
        {"pid": pool_id, "sid": sample_id},
    ).mappings().first()
    if not row:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="Sample not found in this pool")

    sample_hint = _pick_sample_display_id(dict(row))
    pool_code = str(row.get("pool_code") or "")
    report_fp = _find_latest_sample_report_file(pool_code=pool_code, sample_id_hint=sample_hint)
    if report_fp is None or not report_fp.exists():
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="No report file found for this sample")

    det = _json.dumps(
        {
            "action": "tech_report_download",
            "pool_code": pool_code,
            "sample_id": sample_id,
            "sample_id_hint": sample_hint,
            "path": str(report_fp),
        }
    )
    db.execute(
        text(
            "INSERT INTO mdx.audit_logs (user_id, entity_type, entity_id, action, details) "
            "VALUES (:uid, 'sample', :sid, 'tech_report_download', CAST(:det AS jsonb))"
        ),
        {"uid": user.get("id"), "sid": sample_id, "det": det},
    )
    db.commit()

    from fastapi.responses import FileResponse
    return FileResponse(
        str(report_fp),
        media_type="application/octet-stream",
        filename=report_fp.name,
    )


@router.post("/pools/{pool_id}/samples/{sample_id}/origin")
def update_sample_origin(
    pool_id: int,
    sample_id: int,
    request: Request,
    origin: str = Form(...),
    csrf_token: str | None = Form(None),
    db: Session = Depends(get_db),
    user = Depends(require_auth),
):
    # CSRF check (header or form)
    cookie_token = request.cookies.get(CSRF_COOKIE_NAME)
    header_token = request.headers.get("X-CSRF-Token")
    candidate = header_token or csrf_token
    if not cookie_token or not candidate or cookie_token != candidate:
        from fastapi import HTTPException
        raise HTTPException(status_code=403, detail="CSRF validation failed")

    origin = (origin or "").strip().lower()
    if origin not in ("technical", "clinical"):
        from fastapi import HTTPException
        raise HTTPException(status_code=400, detail="Origin must be 'Technical' or 'Clinical'")
    new_val = True if origin == "technical" else False

    # Load current value
    cur = db.execute(text("SELECT external FROM mdx.samples WHERE id=:sid AND pool_id=:pid"), {"sid": sample_id, "pid": pool_id}).scalar()
    if cur is None:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="Sample not found in this pool")

    # Update if changed
    if bool(cur) != new_val:
        db.execute(text("UPDATE mdx.samples SET external=:val WHERE id=:sid"), {"val": new_val, "sid": sample_id})
        # Audit log
        det = _json.dumps({"from": bool(cur), "to": new_val, "by": user.get("email") or "user"})
        db.execute(
            text("INSERT INTO mdx.audit_logs (user_id, entity_type, entity_id, action, details) VALUES (:uid, 'sample', :sid, 'set_origin', CAST(:det AS jsonb))"),
            {"uid": user.get("id"), "sid": sample_id, "det": det},
        )
        db.commit()

    # Redirect back to pool
    from fastapi.responses import RedirectResponse
    return RedirectResponse(url=str(request.url_for("pool_detail", pool_id=pool_id)), status_code=303)


from ..services.remote_runner import remote_exec, remote_exec_on, RemoteSubmitError


def _run_generate_tech_reports_task(
    *,
    pool_id: int,
    pool_code: str,
    user_id: int | None,
    sample_id_hint: str | None = None,
) -> None:
    """Run the remote technical-report script and write start/stdout audit rows."""
    from ..db import SessionLocal
    import shlex as _sh

    settings = get_settings()
    tdb = SessionLocal()
    try:
        use_web = bool((settings.remote_webserver_host or "").strip())
        host = settings.remote_webserver_host if use_web else settings.remote_host
        port = settings.remote_webserver_port if use_web else settings.remote_port
        user = settings.remote_webserver_user if use_web else settings.remote_user
        pwd = settings.remote_webserver_password if use_web else settings.remote_password
        py = (settings.remote_webserver_python_cmd if use_web else settings.remote_python_cmd) or "python3"
        script_path = (
            settings.remote_webserver_tech_reports_script
            if (use_web and settings.remote_webserver_tech_reports_script)
            else settings.remote_tech_reports_script
        )

        args = [str(pool_code)]
        if sample_id_hint:
            args.extend(["--sample-id", str(sample_id_hint)])
        start_action = "tech_reports_rerun_start" if sample_id_hint else "tech_reports_start"
        done_action = "tech_reports_rerun_stdout" if sample_id_hint else "tech_reports_stdout"

        start_det = _json.dumps(
            {
                "action": start_action,
                "pool_code": pool_code,
                "script": script_path,
                "args": args,
                "sample_id_hint": sample_id_hint,
                "only_external": True,
                "remote": True,
                "host": host,
            }
        )
        tdb.execute(
            text(
                "INSERT INTO mdx.audit_logs (user_id, entity_type, entity_id, action, details) "
                "VALUES (:uid, 'pool', :pid, :action, CAST(:det AS jsonb))"
            ),
            {"uid": user_id, "pid": pool_id, "action": start_action, "det": start_det},
        )
        tdb.commit()

        env_export = "export DATABASE_URL={}".format(_sh.quote(settings.database_url))
        cmd_args = " ".join(_sh.quote(str(a)) for a in args)
        cmd = "{} && {} {} {}".format(
            env_export,
            _sh.quote(py),
            _sh.quote(script_path),
            cmd_args,
        )

        rc = None
        out = ""
        err = ""
        try:
            if use_web:
                res = remote_exec_on(host, port, user, pwd, cmd)
            else:
                res = remote_exec(cmd)
            if not res.get("ok"):
                rc = 1
                err = f"remote_unavailable: {res.get('reason','unknown')}"
            else:
                rc = int(res.get("code", 0))
                out = (res.get("stdout") or "")[-8000:]
                err = (res.get("stderr") or "")[-8000:]
        except RemoteSubmitError as e:
            rc = 1
            err = f"ssh_error: {e}"
        except Exception as e:
            rc = 1
            # Keep the exception type in the audit row so a message-less failure
            # still leaves a useful breadcrumb for operators.
            err = f"exception: {e.__class__.__name__}: {e}"

        done_det = _json.dumps(
            {
                "action": done_action,
                "pool_code": pool_code,
                "script": script_path,
                "args": args,
                "sample_id_hint": sample_id_hint,
                "only_external": True,
                "remote": True,
                "host": host,
                "returncode": rc,
                "stdout": out,
                "stderr": err,
            }
        )
        tdb.execute(
            text(
                "INSERT INTO mdx.audit_logs (entity_type, entity_id, action, details) "
                "VALUES ('pool', :pid, :action, CAST(:det AS jsonb))"
            ),
            {"pid": pool_id, "action": done_action, "det": done_det},
        )
        tdb.commit()
    finally:
        tdb.close()


def _run_pool_technical_transfer_task(
    *,
    pool_id: int,
    pool_code: str,
    user_id: int | None,
    dry_run: bool = False,
) -> None:
    """Submit remote technical transfer jobs grouped by origin."""
    from ..db import SessionLocal

    tdb = SessionLocal()
    try:
        settings = get_settings()
        start_det = _json.dumps(
            {
                "action": "tech_transfer_start",
                "pool_code": pool_code,
                "dry_run": bool(dry_run),
                "host": settings.tech_transfer_host,
            }
        )
        tdb.execute(
            text(
                "INSERT INTO mdx.audit_logs (user_id, entity_type, entity_id, action, details) "
                "VALUES (:uid, 'pool', :pid, 'tech_transfer_start', CAST(:det AS jsonb))"
            ),
            {"uid": user_id, "pid": pool_id, "det": start_det},
        )
        tdb.commit()

        try:
            results = submit_pool_transfers(
                tdb,
                pool_id=pool_id,
                pool_code=pool_code,
                dry_run=dry_run,
            )
            payload = [
                {
                    "origin": res.origin,
                    "sample_ids": res.sample_ids,
                    "work_dir": res.work_dir,
                    "command": res.command,
                    "remote_result": res.remote_result,
                }
                for res in results
            ]
            det = _json.dumps(
                {
                    "action": "tech_transfer_result",
                    "pool_code": pool_code,
                    "dry_run": bool(dry_run),
                    "results": payload,
                }
            )
            action = "tech_transfer_result"
        except TechnicalTransferError as exc:
            det = _json.dumps(
                {
                    "action": "tech_transfer_failed",
                    "pool_code": pool_code,
                    "dry_run": bool(dry_run),
                    "error": str(exc),
                }
            )
            action = "tech_transfer_failed"

        tdb.execute(
            text(
                "INSERT INTO mdx.audit_logs (user_id, entity_type, entity_id, action, details) "
                "VALUES (:uid, 'pool', :pid, :action, CAST(:det AS jsonb))"
            ),
            {"uid": user_id, "pid": pool_id, "action": action, "det": det},
        )
        tdb.commit()
    finally:
        tdb.close()


@router.post("/pools/{pool_id}/process")
def process_pool(
    pool_id: int,
    request: Request,
    confirm_text: str = Form(...),
    csrf_token: str | None = Form(None),
    db: Session = Depends(get_db),
    user = Depends(require_auth),
    background_tasks: BackgroundTasks = None,
):
    # CSRF validation
    cookie_token = request.cookies.get(CSRF_COOKIE_NAME)
    header_token = request.headers.get("X-CSRF-Token")
    candidate = header_token or csrf_token
    if not cookie_token or not candidate or cookie_token != candidate:
        from fastapi import HTTPException
        raise HTTPException(status_code=403, detail="CSRF validation failed")

    # Require explicit confirmation text to avoid accidental submissions
    if (confirm_text or "").strip().lower() != "confirm":
        from fastapi import HTTPException
        raise HTTPException(status_code=400, detail="Type 'Confirm' to proceed")

    # Load pool and enforce server-side status check
    prow = db.execute(
        text("SELECT id, pool_code, status, pipeline FROM mdx.pools WHERE id = :pid"), {"pid": pool_id}
    ).mappings().first()
    if not prow:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="Pool not found")
    pool_code = str(prow["pool_code"]) if prow.get("pool_code") is not None else ""
    status = (prow.get("status") or "").strip().lower()
    if status != "completed":
        from fastapi import HTTPException
        raise HTTPException(status_code=400, detail="Pool must be Completed to process")

    # Branch processing by pipeline type
    pipeline_label = (prow.get("pipeline") or "").strip()
    pl = (pipeline_label or "").lower()
    if pl not in ("somatic", "germline", "cfdna", "mixed"):
        # Record an audit note and return with a friendly message
        try:
            det = _json.dumps({"by": user.get("email") or "user", "pool_code": pool_code, "pipeline": pipeline_label})
            db.execute(
                text("INSERT INTO mdx.audit_logs (user_id, entity_type, entity_id, action, details) VALUES (:uid, 'pool', :pid, 'process_skip_unknown_pipeline', CAST(:det AS jsonb))"),
                {"uid": user.get("id"), "pid": pool_id, "det": det},
            )
            db.commit()
        except Exception:
            pass
        from fastapi.responses import RedirectResponse
        return RedirectResponse(url=f"{request.url_for('pool_detail', pool_id=pool_id)}?msg=process_unknown_pipeline", status_code=303)

    # Teaching note: We run the technical report generator (somatic) or the
    # germline importer as a background task so the request returns immediately.
    # so the request returns immediately. The generator script will itself
    # filter to ONLY technical samples (samples.external = TRUE).

    def _run_generate_tech_reports(pool_id: int, pool_code: str, user_id: int | None) -> None:
        _run_generate_tech_reports_task(
            pool_id=pool_id,
            pool_code=pool_code,
            user_id=user_id,
        )

    def _run_pool_technical_transfer(pool_id: int, pool_code: str, user_id: int | None) -> None:
        _run_pool_technical_transfer_task(
            pool_id=pool_id,
            pool_code=pool_code,
            user_id=user_id,
        )

    # Export vPanel genelist files before any downstream technical report work.
    # This keeps the panel definition used by the report generator in sync with
    # the latest sample-level vpanel assignments.
    try:
        genelist_export = export_pool_vpanel_genelists(db, pool_id, pool_code)
        det = _json.dumps(
                {
                    "action": "genelist_export",
                    "pool_code": pool_code,
                    "context": "process_pool",
                    "output_dir": str(genelist_export.analysis_output_dir),
                    "mirror_output_dir": str(genelist_export.report_output_dir),
                    "reports_output_dir": str(genelist_export.reports_output_dir),
                    "count": genelist_export.count,
                    "files_written": genelist_export.files_written,
                    "failed_count": genelist_export.failed_count,
                    "failures": genelist_export.failures[:20],
                }
        )
        db.execute(
            text(
                "INSERT INTO mdx.audit_logs (user_id, entity_type, entity_id, action, details) "
                "VALUES (:uid, 'pool', :pid, 'genelist_export', CAST(:det AS jsonb))"
            ),
            {"uid": user.get("id"), "pid": pool_id, "det": det},
        )
    except Exception as e:
        try:
            det = _json.dumps(
                {
                    "action": "genelist_export",
                    "pool_code": pool_code,
                    "context": "process_pool",
                    "ok": False,
                    "error": str(e),
                }
            )
            db.execute(
                text(
                    "INSERT INTO mdx.audit_logs (user_id, entity_type, entity_id, action, details) "
                    "VALUES (:uid, 'pool', :pid, 'genelist_export', CAST(:det AS jsonb))"
                ),
                {"uid": user.get("id"), "pid": pool_id, "det": det},
            )
        except Exception:
            pass

    # Kick off background task based on pipeline
    tracker_xlsx_ok = False
    try:
        _generate_pool_tracker_xlsx(db, pool_id, pool_code)
        tracker_xlsx_ok = True
    except Exception as e:
        try:
            det = _json.dumps({"pool_code": pool_code, "error": str(e)})
            db.execute(
                text(
                    "INSERT INTO mdx.audit_logs (user_id, entity_type, entity_id, action, details) "
                    "VALUES (:uid, 'pool', :pid, 'tracker_xlsx_failed', CAST(:det AS jsonb))"
                ),
                {"uid": user.get("id"), "pid": pool_id, "det": det},
            )
            db.commit()
        except Exception:
            pass

    if background_tasks is not None:
        try:
            settings = get_settings()
            if settings.tech_transfer_enabled and pl == "somatic":
                background_tasks.add_task(_run_pool_technical_transfer, pool_id, pool_code, user.get("id"))
        except Exception:
            pass
        if pl == "somatic":
            background_tasks.add_task(_run_generate_tech_reports, pool_id, pool_code, user.get("id"))
            # Optionally also send to external Reporter API
            try:
                settings = get_settings()
                if settings.somatic_import_enabled:
                    from ..services.external_importer import import_somatic_for_pool
                    background_tasks.add_task(import_somatic_for_pool, pool_id, pool_code, user.get("id"))
            except Exception:
                pass
        elif pl == "germline":
            # Defer to importer service
            try:
                settings = get_settings()
                if settings.germline_import_enabled:
                    from ..services.external_importer import import_germline_for_pool
                    background_tasks.add_task(import_germline_for_pool, pool_id, pool_code, user.get("id"))
            except Exception:
                pass
        elif pl == "cfdna":
            # cfDNA processing currently performs external API export only (no report generation).
            try:
                settings = get_settings()
                if settings.cfdna_import_enabled:
                    from ..services.external_importer import import_cfdna_for_pool
                    background_tasks.add_task(import_cfdna_for_pool, pool_id, pool_code, user.get("id"))
            except Exception:
                pass
        elif pl == "mixed":
            # Mixed processing performs external API export (no technical report generation).
            try:
                settings = get_settings()
                if settings.mixed_import_enabled:
                    from ..services.external_importer import import_mixed_for_pool
                    background_tasks.add_task(import_mixed_for_pool, pool_id, pool_code, user.get("id"))
            except Exception:
                pass

    # Update pool status to 'processed' immediately after user initiates processing.
    # This removes the Process button on reload and communicates the state in UI.
    # Be resilient across schemas: prefer enum cast, fallback to plain text where needed.
    try:
        db.execute(text("UPDATE mdx.pools SET status = 'processed'::mdx.pool_status WHERE id = :pid"), {"pid": pool_id})
        db.commit()
    except Exception:
        # If enum value not present or cast fails, rollback and attempt a plain-text update
        db.rollback()
        try:
            db.execute(text("UPDATE mdx.pools SET status = :s WHERE id = :pid"), {"pid": pool_id, "s": "processed"})
            db.commit()
        except Exception:
            db.rollback()

    if tracker_xlsx_ok:
        try:
            det = _json.dumps({"pool_code": pool_code, "path": f"001.reports/{pool_code}/{pool_code}.tracker.xlsx"})
            db.execute(
                text(
                    "INSERT INTO mdx.audit_logs (user_id, entity_type, entity_id, action, details) "
                    "VALUES (:uid, 'pool', :pid, 'tracker_xlsx_generated', CAST(:det AS jsonb))"
                ),
                {"uid": user.get("id"), "pid": pool_id, "det": det},
            )
            db.commit()
        except Exception:
            db.rollback()

    # Redirect back to pool with a toast message
    from fastapi.responses import RedirectResponse
    return RedirectResponse(url=f"{request.url_for('pool_detail', pool_id=pool_id)}?msg=processed", status_code=303)


@router.post("/pools/{pool_id}/delete")
def delete_pool(
    pool_id: int,
    request: Request,
    confirm_text: str = Form(...),
    csrf_token: str | None = Form(None),
    db: Session = Depends(get_db),
    user = Depends(require_auth),
):
    # CSRF validation
    cookie_token = request.cookies.get(CSRF_COOKIE_NAME)
    header_token = request.headers.get("X-CSRF-Token")
    candidate = header_token or csrf_token
    if not cookie_token or not candidate or cookie_token != candidate:
        from fastapi import HTTPException
        raise HTTPException(status_code=403, detail="CSRF validation failed")

    # Require explicit confirmation
    if (confirm_text or "").strip().upper() != "DELETE":
        from fastapi import HTTPException
        raise HTTPException(status_code=400, detail="Type 'DELETE' to confirm")

    # Load pool and ensure status is sequencing
    prow = db.execute(
        text("SELECT id, pool_code, status::text AS status FROM mdx.pools WHERE id=:pid"),
        {"pid": pool_id},
    ).mappings().first()
    if not prow:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="Pool not found")
    if (prow["status"] or "").lower() != "sequencing":
        from fastapi import HTTPException
        raise HTTPException(status_code=409, detail="Only pools in 'sequencing' can be deleted")

    # Clean slate: remove data rows but keep the pool entry (preserve Pool_ID)
    # 1) Delete samples for this pool
    db.execute(text("DELETE FROM mdx.samples WHERE pool_id = :pid"), {"pid": pool_id})
    # 2) Delete runs linked to this pool (samples already removed)
    db.execute(text("DELETE FROM mdx.runs WHERE pool_id = :pid"), {"pid": pool_id})
    # 3) Reset pool fields to pre-import state
    db.execute(
        text(
            "UPDATE mdx.pools SET run_folder_id = NULL, pipeline = NULL, status = 'sequencing'::mdx.pool_status, name = COALESCE(NULLIF(name,''), pool_code) WHERE id = :pid"
        ),
        {"pid": pool_id},
    )

    # Audit log
    import json as _json
    det = _json.dumps({"by": user.get("email") or "user", "pool_code": prow["pool_code"]})
    db.execute(
        text(
            "INSERT INTO mdx.audit_logs (user_id, entity_type, entity_id, action, details) VALUES (:uid, 'pool', :pid, 'reset_pool', CAST(:det AS jsonb))"
        ),
        {"uid": user.get("id"), "pid": pool_id, "det": det},
    )
    db.commit()

    # Redirect to home with a message
    from fastapi.responses import RedirectResponse
    return RedirectResponse(url=f"{request.url_for('home')}?msg=pool_reset", status_code=303)


@router.post("/pools/{pool_id}/samples/{sample_id}/thresholds")
def update_sample_thresholds(
    pool_id: int,
    sample_id: int,
    request: Request,
    coverage: str | None = Form(None),
    min_freq: str | None = Form(None),
    min_alt: str | None = Form(None),
    vpanel_id: int | None = Form(None),
    return_to: str | None = Form(None),
    csrf_token: str | None = Form(None),
    db: Session = Depends(get_db),
    user = Depends(require_auth),
):
    # CSRF check
    cookie_token = request.cookies.get(CSRF_COOKIE_NAME)
    header_token = request.headers.get("X-CSRF-Token")
    candidate = header_token or csrf_token
    if not cookie_token or not candidate or cookie_token != candidate:
        from fastapi import HTTPException
        raise HTTPException(status_code=403, detail="CSRF validation failed")

    # Load current values and ensure sample belongs to pool
    cur = db.execute(
        text("SELECT id, pool_id, coverage, min_freq, min_alt, vpanel, vpanel_id, target_bed FROM mdx.samples WHERE id=:sid AND pool_id=:pid"),
        {"sid": sample_id, "pid": pool_id},
    ).mappings().first()
    if not cur:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="Sample not found in this pool")

    # Parse numbers; allow blanks to mean 'no change'
    def _parse_float(val: str | None) -> float | None:
        if val is None or (val.strip() == ""):
            return None
        try:
            return float(val)
        except Exception:
            from fastapi import HTTPException
            raise HTTPException(status_code=400, detail=f"Invalid number: {val}")

    def _parse_int(val: str | None) -> int | None:
        if val is None or (val.strip() == ""):
            return None
        try:
            return int(val)
        except Exception:
            from fastapi import HTTPException
            raise HTTPException(status_code=400, detail=f"Invalid integer: {val}")

    cov_new = _parse_float(coverage)
    mf_new = _parse_float(min_freq)
    ma_new = _parse_int(min_alt)
    vp_id_new = vpanel_id

    # Validate ranges if provided
    from fastapi import HTTPException
    if cov_new is not None and not (0.0 <= cov_new <= 1.0):
        raise HTTPException(status_code=400, detail="coverage must be between 0 and 1 (e.g., 0.85)")
    if mf_new is not None and not (0.0 <= mf_new <= 1.0):
        raise HTTPException(status_code=400, detail="min_freq must be between 0 and 1 (e.g., 0.05)")
    if ma_new is not None and ma_new < 0:
        raise HTTPException(status_code=400, detail="min_alt must be >= 0")

    # Build update set only for provided values
    updates = {}
    diffs = {}
    if cov_new is not None and (cur["coverage"] is None or float(cur["coverage"]) != cov_new):
        updates["coverage"] = cov_new
        diffs["coverage"] = {
            "from": (float(cur["coverage"]) if cur["coverage"] is not None else None),
            "to": cov_new,
        }
    if mf_new is not None and (cur["min_freq"] is None or float(cur["min_freq"]) != mf_new):
        updates["min_freq"] = mf_new
        diffs["min_freq"] = {
            "from": (float(cur["min_freq"]) if cur["min_freq"] is not None else None),
            "to": mf_new,
        }
    if ma_new is not None and (cur["min_alt"] is None or int(cur["min_alt"]) != ma_new):
        updates["min_alt"] = ma_new
        diffs["min_alt"] = {
            "from": (int(cur["min_alt"]) if cur["min_alt"] is not None else None),
            "to": ma_new,
        }

    # Optional: update vpanel with constraint check against target_bed
    # and automatic min_freq sync from vpanel VAF when min_freq is not
    # explicitly provided in the form.
    pool_status = db.execute(text("SELECT status::text FROM mdx.pools WHERE id=:pid"), {"pid": pool_id}).scalar()
    allow_vpanel_edit = (str(pool_status or '').lower() != 'processed')
    if allow_vpanel_edit and ((vp_id_new is None and cur.get("vpanel_id") is not None) or (vp_id_new is not None and vp_id_new != (cur.get("vpanel_id") or None))):
        # If setting a non-null virtual panel, validate it matches sample target_bed.
        selected_vpanel_vaf = None
        if vp_id_new is not None:
            row = db.execute(
                text("SELECT panel_base, vaf FROM mdx.vpanels WHERE id=:id AND active=TRUE"),
                {"id": vp_id_new},
            ).mappings().first()
            if not row:
                from fastapi import HTTPException
                raise HTTPException(status_code=400, detail=f"Unknown or inactive vpanel")
            panel_base = (row.get("panel_base") or "").strip()
            try:
                selected_vpanel_vaf = float(row.get("vaf")) if row.get("vaf") is not None else None
            except Exception:
                selected_vpanel_vaf = None
            bed_canon = canonical_target_bed_base(cur.get("target_bed"))
            # Enforce only for target_bed values tied to virtual panel bases.
            if bed_canon and panel_base and bed_canon != panel_base:
                from fastapi import HTTPException
                raise HTTPException(
                    status_code=422,
                    detail=f"Selected vpanel is linked to '{panel_base}', not target_bed '{bed_canon}'",
                )
        updates["vpanel_id"] = vp_id_new
        old_vp = cur.get("vpanel_id")
        diffs["vpanel_id"] = {
            "from": (int(old_vp) if old_vp is not None else None),
            "to": (int(vp_id_new) if vp_id_new is not None else None),
        }
        # Keep sample min_freq aligned with the selected vpanel's VAF unless the
        # user explicitly set min_freq in this same request.
        if mf_new is None and selected_vpanel_vaf is not None:
            cur_mf = (float(cur["min_freq"]) if cur["min_freq"] is not None else None)
            if cur_mf is None or cur_mf != selected_vpanel_vaf:
                updates["min_freq"] = selected_vpanel_vaf
                diffs["min_freq"] = {
                    "from": cur_mf,
                    "to": selected_vpanel_vaf,
                    "reason": "auto_sync_from_vpanel_vaf",
                }

    if updates:
        sets = ", ".join([f"{k} = :{k}" for k in updates.keys()])
        params = {**updates, "sid": sample_id}
        db.execute(text(f"UPDATE mdx.samples SET {sets} WHERE id=:sid"), params)
        # Audit
        det = _json.dumps({"by": user.get("email") or "user", **diffs})
        db.execute(
            text(
                "INSERT INTO mdx.audit_logs (user_id, entity_type, entity_id, action, details) VALUES (:uid, 'sample', :sid, 'update_thresholds', CAST(:det AS jsonb))"
            ),
            {"uid": user.get("id"), "sid": sample_id, "det": det},
        )
        db.commit()

    from fastapi.responses import RedirectResponse
    if (return_to or "").strip().lower() == "pool":
        return RedirectResponse(url=str(request.url_for("pool_detail", pool_id=pool_id)), status_code=303)
    return RedirectResponse(url=str(request.url_for("sample_detail", sample_id=sample_id)), status_code=303)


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
            SELECT qc_outcome, role, qc_at, coalesce(qc_by_name, 'Unknown') AS qc_by_name, notes
            FROM mdx.qc_events
            WHERE sample_id = :sid
            ORDER BY qc_at DESC
            LIMIT 1
            """
        ),
        {"sid": sample_id},
    ).mappings().first()

    # MultiQC stats from general stats JSON
    mqc_stats = None
    gs = db.execute(
        text(
            """
            SELECT data
            FROM mdx.mqc_general_stats
            WHERE sample_id = :sid
            ORDER BY created_at DESC
            LIMIT 1
            """
        ),
        {"sid": sample_id},
    ).scalar()
    if gs:
        # data is JSONB; ensure dict
        if not isinstance(gs, dict):
            import json as _j
            gs = _j.loads(gs)
        # Keep keys/values as-is; template renders key/value rows
        mqc_stats = gs

    # QC coverage retained for display; do not auto-set 'query' from metrics
    qc_cov = _load_qc_cov(db, sample_id)
    if not qc_row:
        from datetime import datetime, timezone
        now_iso = datetime.now(timezone.utc).isoformat()
        qc_row = {
            "qc_outcome": "pass",
            "role": "checker",
            "qc_at": now_iso,
            "qc_by_name": "Auto default",
            "notes": None,
        }

    # Ensure CSRF available for inline forms on this page
    csrf_token = ensure_csrf_cookie(request)
    resp = templates.TemplateResponse(request, "sample_detail.html", {
            "request": request,
            "user": user,
            "sample": dict(row),
            "latest_qc": dict(qc_row) if qc_row else None,
            "mqc_stats": mqc_stats,
            "qc_cov": qc_cov,
            "coverage_pct": (qc_cov.get("aligned_reads_pct") if qc_cov else None),
            "csrf_token": csrf_token,
        },
    )
    resp.headers["Cache-Control"] = "no-store"
    resp.set_cookie(CSRF_COOKIE_NAME, csrf_token, httponly=False, samesite="Lax")
    return resp


# Removed JSON traversal in favor of derived tables


@router.post("/samples/{sample_id}/qc")
def sample_qc_update(
    sample_id: int,
    request: Request,
    outcome: str = Form(...),  # expected 'pass' or 'fail'
    notes: str | None = Form(None),
    csrf_token: str | None = Form(None),
    db: Session = Depends(get_db),
    user = Depends(require_auth),
):
    # Basic CSRF check (form or header)
    cookie_token = request.cookies.get(CSRF_COOKIE_NAME)
    header_token = request.headers.get("X-CSRF-Token")
    candidate = header_token or csrf_token
    if not cookie_token or not candidate or cookie_token != candidate:
        from fastapi import HTTPException
        raise HTTPException(status_code=403, detail="CSRF validation failed")

    # Validate outcome value
    outcome = outcome.lower()
    if outcome not in ("pass", "fail"):
        from fastapi import HTTPException
        raise HTTPException(status_code=400, detail="Invalid QC outcome")

    # Normalize notes: treat empty string as NULL
    if notes is not None and not notes.strip():
        notes = None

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
            VALUES (:sid, :run_id, 'checker', :uid, :uname, CAST(:outcome AS mdx.overall_call), :notes)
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
            VALUES (
              :uid,
              CAST('sample' AS mdx.entity),
              :sid,
              'qc_event',
              jsonb_build_object(
                'outcome', CAST(:outcome AS text),
                'notes', CAST(:notes AS text)
              )
            )
            """
        ),
        {"uid": user["id"], "sid": sample_id, "outcome": outcome, "notes": notes},
    )

    # Persist changes
    db.commit()

    from fastapi.responses import RedirectResponse
    return RedirectResponse(url=str(request.url_for("sample_detail", sample_id=sample_id)), status_code=303)


@router.post("/samples/{sample_id}/origin")
def sample_origin_update(
    sample_id: int,
    request: Request,
    origin: str = Form(...),
    csrf_token: str | None = Form(None),
    db: Session = Depends(get_db),
    user = Depends(require_auth),
):
    # CSRF validation
    cookie_token = request.cookies.get(CSRF_COOKIE_NAME)
    header_token = request.headers.get("X-CSRF-Token")
    candidate = header_token or csrf_token
    if not cookie_token or not candidate or cookie_token != candidate:
        from fastapi import HTTPException
        raise HTTPException(status_code=403, detail="CSRF validation failed")

    # Validate origin
    origin = (origin or "").strip().lower()
    if origin not in ("technical", "clinical"):
        from fastapi import HTTPException
        raise HTTPException(status_code=400, detail="Origin must be 'Technical' or 'Clinical'")
    new_val = True if origin == "technical" else False

    # Fetch and update
    row = db.execute(text("SELECT external FROM mdx.samples WHERE id=:sid"), {"sid": sample_id}).mappings().first()
    if not row:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="Sample not found")
    old_val = bool(row["external"]) if row["external"] is not None else False
    if old_val != new_val:
        db.execute(text("UPDATE mdx.samples SET external=:val WHERE id=:sid"), {"val": new_val, "sid": sample_id})
        det = _json.dumps({"from": old_val, "to": new_val, "by": user.get("email") or "user"})
        db.execute(
            text("INSERT INTO mdx.audit_logs (user_id, entity_type, entity_id, action, details) VALUES (:uid, 'sample', :sid, 'set_origin', CAST(:det AS jsonb))"),
            {"uid": user.get("id"), "sid": sample_id, "det": det},
        )
        db.commit()

    from fastapi.responses import RedirectResponse
    return RedirectResponse(url=str(request.url_for("sample_detail", sample_id=sample_id)), status_code=303)

# DB Explorer (read-only, authenticated)
@router.get("/db")
def db_explorer(request: Request, user = Depends(require_auth), db: Session = Depends(get_db)):
    tables = db.execute(
        text(
            """
            SELECT table_name, table_type
            FROM information_schema.tables
            WHERE table_schema = 'mdx'
            ORDER BY table_name
            """
        )
    ).mappings().all()
    return templates.TemplateResponse(request, "db_explorer.html", {"request": request, "user": user, "tables": [dict(t) for t in tables], "results": None, "error": None},
    )


@router.get("/db/table/{table}")
def db_table_detail(table: str, request: Request, user = Depends(require_auth), db: Session = Depends(get_db)):
    # Basic validation: only allow [a-z0-9_]
    import re
    if not re.fullmatch(r"[a-z0-9_]+", table):
        from fastapi import HTTPException
        raise HTTPException(status_code=400, detail="Invalid table name")

    cols = db.execute(
        text(
            """
            SELECT column_name, data_type, is_nullable
            FROM information_schema.columns
            WHERE table_schema='mdx' AND table_name=:t
            ORDER BY ordinal_position
            """
        ),
        {"t": table},
    ).mappings().all()

    # Fetch sample rows
    rows = []
    if cols:
        rows = db.execute(text(f"SELECT * FROM mdx.{table} LIMIT 50")).mappings().all()

    tables = db.execute(
        text("SELECT table_name, table_type FROM information_schema.tables WHERE table_schema='mdx' ORDER BY table_name")
    ).mappings().all()

    return templates.TemplateResponse(request, "db_explorer.html", {
            "request": request,
            "user": user,
            "tables": [dict(t) for t in tables],
            "selected_table": table,
            "columns": [dict(c) for c in cols],
            "sample": [dict(r) for r in rows],
            "results": None,
            "error": None,
        },
    )


@router.post("/db/query")
def db_run_query(
    request: Request,
    sql: str = Form(...),
    csrf_token: str | None = Form(None),
    user = Depends(require_auth),
    db: Session = Depends(get_db),
):
    cookie_token = request.cookies.get(CSRF_COOKIE_NAME)
    header_token = request.headers.get("X-CSRF-Token")
    candidate = header_token or csrf_token
    error = None
    results = None
    import re
    try:
        if not cookie_token or not candidate or cookie_token != candidate:
            raise ValueError("CSRF validation failed")

        # Very conservative validation: only allow single SELECT statements, no semicolons
        q = (sql or "").strip()
        if not q:
            raise ValueError("Query cannot be empty")
        if ";" in q:
            raise ValueError("Only a single SELECT statement without semicolons is allowed")
        if not re.match(r"(?is)^select\s+", q):
            raise ValueError("Only SELECT statements are allowed")
        # Ensure references are limited to mdx schema by setting search_path (already set) and rejecting explicit other schemas
        if re.search(r"(?i)\b(public|pg_|information_schema)\.", q):
            raise ValueError("Cross-schema queries are not allowed")

        # Apply a soft cap by wrapping if no LIMIT present
        if not re.search(r"(?is)\blimit\b\s+\d+", q):
            q = f"SELECT * FROM ({q}) AS subq LIMIT 200"

        rows = db.execute(text(q)).mappings().all()
        results = [dict(r) for r in rows]
    except Exception as ex:
        error = str(ex)

    # Load tables list for sidebar
    tables = db.execute(
        text("SELECT table_name, table_type FROM information_schema.tables WHERE table_schema='mdx' ORDER BY table_name")
    ).mappings().all()

    return templates.TemplateResponse(request, "db_explorer.html", {
            "request": request,
            "user": user,
            "tables": [dict(t) for t in tables],
            "results": results,
            "error": error,
            "sql": sql,
        },
    )

def _load_qc_cov(db: Session, sample_id: int):
    row = db.execute(
        text(
            """
            SELECT aligned_bases_pct, avg_alignment_cov, aligned_reads_pct
            FROM mdx.qc_coverage_metrics
            WHERE sample_id = :sid
            ORDER BY created_at DESC
            LIMIT 1
            """
        ),
        {"sid": sample_id},
    ).mappings().first()
    return dict(row) if row else None
@router.post("/pools/upload-samplesheet")
async def upload_samplesheet_root(
    request: Request,
    file: UploadFile = File(...),
    pipeline_type: str = Form(...),
    pool_code: str = Form(...),
    csrf_token: str | None = Form(None),
    db: Session = Depends(get_db),
    user = Depends(require_auth),
):
    """
    Upload and import a samplesheet CSV for this pool.

    Teaching note:
    - We parse the CSV in-memory and normalize headers to a canonical set.
    - We upsert the pool, panels, runs (with pipeline label), and samples.
    - We also record the selected pipeline on mdx.pools.pipeline for quick reference.
    """
    # CSRF validation
    cookie_token = request.cookies.get(CSRF_COOKIE_NAME)
    header_token = request.headers.get("X-CSRF-Token")
    candidate = header_token or csrf_token
    if not cookie_token or not candidate or cookie_token != candidate:
        from fastapi import HTTPException
        raise HTTPException(status_code=403, detail="CSRF validation failed")

    # Validate pipeline selection.
    # Teaching note:
    # - Mixed uploads are allowed.
    # - Processing behavior remains controlled by downstream pool/process rules.
    allowed = {"Somatic", "Germline", "cfDNA", "Mixed"}
    if pipeline_type not in allowed:
        from fastapi import HTTPException
        raise HTTPException(status_code=422, detail="Invalid pipeline type")

    # Effective pool code is provided on the form; normalize case to 'Pool_' prefix
    # Teaching note: avoid burdening users with exact casing; we store canonical form.
    # Example: 'PooL_3895' -> 'Pool_3895'
    # Generated format 'Pool_YYYYNNNN' is already canonical.
    def _canon_pool_code(val: str) -> str:
        vv = (val or "").strip()
        import re as _re_pc
        if _re_pc.match(r"(?i)^pool_", vv):
            return "Pool_" + vv[5:]
        return vv

    effective_pool_code = _canon_pool_code(pool_code)
    if not effective_pool_code:
        from fastapi import HTTPException
        raise HTTPException(status_code=422, detail="Pool_ID is required")

    # Parse CSV from uploaded file (utf-8-sig), skipping comment lines starting with '#'
    import csv, io, re
    content = await file.read()

    # Detect Epic-format header (case/space-insensitive).
    # Teaching note:
    # - This header contract is anchored to the current operational Epic export
    #   shape rather than a looser legacy guess.
    # - If the upstream format changes again, update this list to match the
    #   real sheet operators receive.
    epic_headers_norm = {
        "samp_id",
        "s_mrn",
        "s_tag",
        "samp_name",
        "run_id",
        "index_id",
        "index",
        "index2",
        "seq_plat",
        "seq_type",
        "target_bed",
        "g_spid",
        "g_mrn",
        "g_tag",
        "vpanel",
        "umi",
        "tag",
        "tumour_type",
        "trial_name",
        "tumour_content",
        "reservation",
        "collaborator",
        "gender",
        "test_specimen_id",
        "test",
    }
    def _hdr_norm(k: str) -> str:
        k0 = (k or "").strip().lower()
        k0 = re.sub(r"\s+", " ", k0).replace(" ", "_")
        return k0
    peek = io.StringIO(content.decode("utf-8-sig", errors="replace"))
    rdr0 = csv.reader(peek)
    first_row = None
    for rr in rdr0:
        if not rr:
            continue
        if (rr[0] or "").lstrip().startswith("#"):
            continue
        first_row = rr
        break
    is_epic = False
    if first_row:
        hdrs_norm = {_hdr_norm(h) for h in first_row}
        is_epic = epic_headers_norm.issubset(hdrs_norm)

    # Enforce filename convention and preserve exact filename on disk
    orig_name = (file.filename or "").strip()
    # Basic sanitization: strip path separators to avoid directory traversal
    safe_name = (orig_name or "samplesheet.hpc.csv").replace("/", "_").replace("\\", "_")
    if (not is_epic) and (not safe_name.lower().endswith(".hpc.csv")):
        # Friendly error: require the .hpc.csv naming convention
        sql = (
            """
            SELECT p.id, p.pool_code, p.name, p.status, p.pipeline, p.run_folder_id,
                   COALESCE(v.sample_count, 0) AS sample_count, v.last_run_at
            FROM mdx.pools p
            LEFT JOIN mdx.v_pool_summary v ON v.id = p.id
            ORDER BY p.pool_code
            LIMIT 50
            """
        )
        p_rows = db.execute(text(sql))
        pools = [dict(r._mapping) for r in p_rows]
        csrf = ensure_csrf_cookie(request)
        resp = templates.TemplateResponse(request, "home.html", {
                "request": request,
                "user": user,
                "pools": pools,
                "csrf_token": csrf,
                "message": None,
                "error_popup": "Filename must end with .hpc.csv",
                "select_tab": "upload",
            },
        )
        from ..security.csrf import CSRF_COOKIE_NAME as _CN
        resp.set_cookie(_CN, csrf, httponly=False, samesite="Lax")
        # End the read-only transaction to avoid idle-in-transaction workers.
        db.rollback()
        return resp

    # Save the uploaded file to configured samplesheets_root for traceability/reuse
    # Teaching note:
    # - Preserve exact filename provided by the user (sanitized).
    # - Path root is configurable via Settings.samplesheets_root (see app/config.py).
    saved_path_str: str | None = None
    try:
        settings = get_settings()
        root = Path(settings.samplesheets_root)
        root.mkdir(parents=True, exist_ok=True)
        original_epic_path = None
        # Defer writing .hpc.csv until validations pass
        pending_hpc_path = None  # type: ignore[var-annotated]
        pending_hpc_bytes = None  # type: ignore[var-annotated]
        if is_epic:
            # Save original as .epic.csv
            if safe_name.lower().endswith(".hpc.csv"):
                epic_name = safe_name[:-8] + ".epic.csv"
            elif safe_name.lower().endswith(".csv"):
                epic_name = safe_name[:-4] + ".epic.csv"
            else:
                epic_name = safe_name + ".epic.csv"
            dest_epic = root / epic_name
            with dest_epic.open("wb") as fh:
                fh.write(content)
            original_epic_path = str(dest_epic)

            # Convert Epic → old format using shared converter
            epi_io = io.StringIO(content.decode("utf-8-sig", errors="replace"))
            epi_rdr = csv.DictReader(epi_io)
            def _nk(k: str) -> str:
                k0 = (k or "").strip().lower()
                k0 = re.sub(r"\s+", " ", k0).replace(" ", "_")
                return k0
            new_rows: list[dict] = []
            for rec in epi_rdr:
                nr: dict[str, str] = {}
                for k, v in (rec or {}).items():
                    nr[_nk(k)] = v
                new_rows.append(nr)
            # Epic strict check: require all of Samp_ID, S_MRN, S_tag to be present per row
            epic_errors: list[str] = []
            for i, rr in enumerate(new_rows, start=2):  # header = line 1
                a = (rr.get("samp_id") or "").strip()
                b = (rr.get("s_mrn") or "").strip()
                c = (rr.get("s_tag") or "").strip()
                g1 = (rr.get("g_spid") or "").strip()
                g2 = (rr.get("g_mrn") or "").strip()
                g3 = (rr.get("g_tag") or "").strip()
                missing = []
                if not a:
                    missing.append("Samp_ID")
                if not b:
                    missing.append("S_MRN")
                if not c:
                    missing.append("S_tag")
                if not g1:
                    missing.append("G_SPID")
                if not g2:
                    missing.append("G_MRN")
                if not g3:
                    missing.append("G_tag")
                if missing:
                    epic_errors.append(f"Line {i}: Missing required Epic fields: {', '.join(missing)}")
            if epic_errors:
                sql = (
                    """
                    SELECT p.id, p.pool_code, p.name, p.status, p.pipeline, p.run_folder_id,
                           COALESCE(v.sample_count, 0) AS sample_count, v.last_run_at
                    FROM mdx.pools p
                    LEFT JOIN mdx.v_pool_summary v ON v.id = p.id
                    ORDER BY p.pool_code
                    LIMIT 50
                    """
                )
                p_rows = db.execute(text(sql))
                pools = [dict(r._mapping) for r in p_rows]
                csrf = ensure_csrf_cookie(request)
                resp = templates.TemplateResponse(request, "home.html", {
                        "request": request,
                        "user": user,
                        "pools": pools,
                        "csrf_token": csrf,
                        "message": None,
                        "error_popup": "\n".join(epic_errors),
                        "select_tab": "upload",
                    },
                )
                from ..security.csrf import CSRF_COOKIE_NAME as _CN
                resp.set_cookie(_CN, csrf, httponly=False, samesite="Lax")
                # End the read-only transaction to avoid idle-in-transaction workers.
                db.rollback()
                return resp
            try:
                from scripts.convert_samplesheet_new_to_old import convert_rows as _conv_rows
                # Fill blank tag values during Epic->HPC conversion:
                # - Germline remains 'Germline' (existing behavior via pipeline_type)
                # - Somatic becomes 'tumour'
                # - Others fall back to the pipeline label if desired
                _default_tag = "tumour" if (pipeline_type or "").strip().lower() == "somatic" else pipeline_type
                conv_rows = _conv_rows(new_rows, pool_id=effective_pool_code, default_tag=_default_tag)
            except Exception:
                conv_rows = []

            # For Epic format, promote specimen-source IDs to PCGR codes before
            # we persist the converted HPC rows. This keeps the SQL sample row
            # and the on-disk artifact aligned.
            _apply_epic_specimen_source_mapping(conv_rows, db)
            conv_name = f"{effective_pool_code}.hpc.csv"
            # Build converted CSV in-memory
            out_buf = io.StringIO()
            fieldnames = [
                "proj_id","samp_id","samp_name","run_id","pool_id","index_id","index","index2",
                "seq_plat","seq_type","target_bed","gatk_grp","vpanel","umi","tag","tumour_type",
                "trial_name","tumour_content","reservation","collaborator","gender","specimensourcedescription","lane",
            ]
            wr = csv.DictWriter(out_buf, fieldnames=fieldnames, extrasaction="ignore")
            wr.writeheader()
            for rr in conv_rows:
                wr.writerow(rr)
            pending_hpc_bytes = out_buf.getvalue().encode("utf-8")
            pending_hpc_path = root / conv_name
            # For downstream parsing in this request, use converted content
            content = pending_hpc_bytes
            safe_name = conv_name
        else:
            # Keep uploaded HPC in-memory; persist after validations
            pending_hpc_path = root / safe_name
            pending_hpc_bytes = content
            original_epic_path = None
    except Exception:
        # Non-fatal: proceed with in-memory import even if saving fails
        # but clear any aborted transaction from failed DB lookups.
        db.rollback()
        saved_path_str = None
        original_epic_path = None
        pending_hpc_path = None
        pending_hpc_bytes = None

    text_io = io.StringIO(content.decode("utf-8-sig", errors="replace"))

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

    class NoComment:
        def __init__(self, f):
            self.f = f
        def __iter__(self):
            for line in self.f:
                s = line.lstrip()
                if not s or s.startswith("#"):
                    continue
                yield line

    rdr = csv.DictReader(NoComment(text_io))
    rows: list[dict] = []
    for r in rdr:
        nr: dict[str, str] = {}
        orig_map: dict[str, str] = {}
        for k, v in r.items():
            nk = norm_key(k)
            nr[nk] = v
            # Track original header for provenance
            if nk not in orig_map:
                orig_map[nk] = k
        nr["__orig_headers"] = orig_map
        # Preserve source line number for user-facing validation/import errors.
        nr["__line_number"] = len(rows) + 2  # header is line 1
        rows.append(nr)

    # Normalize/override pool_id in each row to match effective pool code (canonical)
    for rr in rows:
        rr["pool_id"] = effective_pool_code

    if not rows:
        from fastapi import HTTPException
        raise HTTPException(status_code=400, detail="Samplesheet is empty or unreadable")

    # Note: We now defer creating on-disk artifacts (.hpc.csv and demultiplex.csv)
    # until after all validations (including XML checks and duplicate run guard).

    # 1) Validate with package validator (manual upload only)
    from ..validators.validate_samplesheet import SamplesheetValidator  # type: ignore
    error_lines: list[str] = []
    # Build vpanel mapping for validator: map each vpanel key to allowed target bed bases.
    # Defensive rollback: earlier DB lookups in this request may have failed.
    db.rollback()
    vp_map_rows = db.execute(text("SELECT name, version, panel_base FROM mdx.vpanels")).mappings().all()
    vp_allowed_map: dict[str, list[str]] = {}
    for r in vp_map_rows:
        nm = (r.get("name") or "").strip()
        ver = (r.get("version") or "").strip()
        panel_base = (r.get("panel_base") or "").strip()
        if not nm or not panel_base:
            continue
        keys = [nm, nm.upper()]
        if ver:
            keys.extend([f"{nm}v{ver}", f"{nm.upper()}V{ver}"])
        for key in keys:
            current = vp_allowed_map.setdefault(key, [])
            if panel_base not in current:
                current.append(panel_base)
    # Inject a DB-backed pool existence check to allow generated Pool_IDs (Pool_YYYYNNNN)
    def _pool_exists(code: str) -> bool:
        try:
            exists = db.execute(text("SELECT 1 FROM mdx.pools WHERE pool_code=:c"), {"c": code}).scalar()
            return bool(exists)
        except Exception:
            return False
    validator = SamplesheetValidator(vp_allowed_map, pool_exists_fn=_pool_exists)
    def _friendly_validator_error(err: str) -> str:
        emap = {
            "vpanel": "vpanel is required and cannot be blank",
            "vpanel_not_found": "vpanel is not recognized in configured virtual panels",
            "target_bed_not_allowed": "target_bed is not allowed for the selected vpanel",
            "target_bed_version_required": "target_bed must include a version (for example RMH200Solidv3 or Haemoncv3)",
        }
        return emap.get(err, err)
    # Somatic-specific bedfile guard:
    # if user selected Somatic pipeline on upload, each row must use one of
    # the two accepted bed labels in the sheet.
    is_somatic_upload = (pipeline_type or "").strip().lower() == "somatic"
    is_cfdna_upload = (pipeline_type or "").strip().lower() == "cfdna"
    is_mixed_upload = (pipeline_type or "").strip().lower() == "mixed"
    somatic_allowed_beds = {"RMH200Solid", "Haemonc"}
    # Line numbers start at 2 (header is line 1)
    for i, rr in enumerate(rows, start=2):
        newline_cols = find_embedded_newline_columns(rr)
        if newline_cols:
            cols = ", ".join(newline_cols)
            error_lines.append(
                f"Line {i}: embedded line break detected in column(s): {cols}. "
                "Remove line breaks from the cell before upload."
            )
        try:
            errs = validator.validate_row(rr)
        except Exception as e:
            errs = [f"validator_exception: {e}"]
        # cfDNA exception: allow blank vpanel entries while preserving all other validation.
        if is_cfdna_upload and not (rr.get("vpanel") or "").strip():
            errs = [e for e in errs if e not in {"vpanel", "vpanel_not_found", "target_bed_not_allowed"}]
        if is_somatic_upload:
            if is_somatic_wgs_override_row(rr.get("seq_type"), rr.get("target_bed"), rr.get("vpanel")):
                errs = [e for e in errs if e != "target_bed_version_required"]
            elif is_unversioned_somatic_bed(rr.get("target_bed")):
                errs.append("target_bed_version_required")
            else:
                bed_val = canonical_target_bed_base(rr.get("target_bed"))
                if bed_val not in somatic_allowed_beds:
                    # Keep wording explicit for UI and operators triaging uploads.
                    error_lines.append(f"Not somatic bedfile row {i}")
        if errs:
            error_lines.append(f"Line {i}: {', '.join(_friendly_validator_error(e) for e in errs)}")

    if error_lines:
        # Re-render home with an error popup and keep Upload tab selected
        sql = (
            """
            SELECT p.id, p.pool_code, p.name, p.status, p.pipeline, p.run_folder_id,
                   COALESCE(v.sample_count, 0) AS sample_count, v.last_run_at
            FROM mdx.pools p
            LEFT JOIN mdx.v_pool_summary v ON v.id = p.id
            ORDER BY p.pool_code
            LIMIT 50
            """
        )
        p_rows = db.execute(text(sql))
        pools = [dict(r._mapping) for r in p_rows]
        csrf = ensure_csrf_cookie(request)
        resp = templates.TemplateResponse(request, "home.html", {
                "request": request,
                "user": user,
                "pools": pools,
                "csrf_token": csrf,
                "message": None,
                "error_popup": "\n".join(error_lines),
                "select_tab": "upload",
            },
        )
        from ..security.csrf import CSRF_COOKIE_NAME as _CN
        resp.set_cookie(_CN, csrf, httponly=False, samesite="Lax")
        # End the read-only transaction to avoid idle-in-transaction workers.
        db.rollback()
        return resp

    # 1b) For Somatic/Germline uploads, resolve tumour_type via sample-mcodes API.
    # Epic uploads already carry a local specimen-source -> PCGR translation, so
    # we keep that as the persisted source of truth instead of re-overriding it.
    # If lookup fails for a non-Epic row, fall back to 0|Any and continue import.
    mcodes_summary = (
        apply_mcodes_tumourtype_overrides(rows, db, pipeline_type)
        if not is_epic
        else None
    )
    mcodes_failed_lines: set[int] = set()
    if mcodes_summary and mcodes_summary.errors:
        for err in mcodes_summary.errors:
            if int(err.line or 0) > 0:
                mcodes_failed_lines.add(int(err.line))
    for rr in rows:
        try:
            line_no = int(rr.get("__line_number") or 0)
        except Exception:
            line_no = 0
        if line_no in mcodes_failed_lines:
            rr["tumour_type"] = "0|Any"

    def _rebuild_hpc_csv_bytes_from_rows(parsed_rows: list[dict]) -> bytes:
        """Rebuild the persisted .hpc.csv from the post-processed row state.

        Teaching note:
        - We do this late in the request so persisted upload artifacts reflect
          successful enrichment steps like sample-mcodes tumour_type overrides.
        - We preserve the original normalized column order where possible and
          append any newly introduced columns (for example
          ``specimensourcedescription``) at the end.
        """
        if not parsed_rows:
            return b""

        first_orig_map = parsed_rows[0].get("__orig_headers") or {}
        ordered_keys: list[str] = []
        seen_keys: set[str] = set()
        for norm_key in first_orig_map.keys():
            if norm_key in {"__orig_headers", "__line_number"}:
                continue
            ordered_keys.append(norm_key)
            seen_keys.add(norm_key)

        for row in parsed_rows:
            for key in row.keys():
                if key in {"__orig_headers", "__line_number"} or key in seen_keys:
                    continue
                ordered_keys.append(key)
                seen_keys.add(key)

        out_buf = io.StringIO()
        writer = csv.DictWriter(out_buf, fieldnames=ordered_keys, extrasaction="ignore")
        writer.writeheader()
        for row in parsed_rows:
            out_row = {
                key: ("" if row.get(key) is None else row.get(key))
                for key in ordered_keys
            }
            writer.writerow(out_row)
        return out_buf.getvalue().encode("utf-8")

    # Determine runs present
    run_names = sorted({r.get("run_id") for r in rows if r.get("run_id")})
    if not run_names:
        from fastapi import HTTPException
        cols = sorted({k for r in rows for k in r.keys()})
        raise HTTPException(status_code=400, detail=f"No run_id values found; columns seen: {cols}")

    # Validate ExperimentName in RunParameters.xml matches the Pool_ID (exact)
    # and parse RunInfo.xml read cycles for Mixed overrides.
    # Only run for UI uploads; supports multiple run folders if present.
    run_read_cycles_by_name: dict[str, dict[int, int]] = {}
    reagent_kit_by_run_name: dict[str, str] = {}
    try:
        settings = get_settings()
        run_root = Path(settings.interop_root)
        xml_errors: list[str] = []
        import xml.etree.ElementTree as ET

        def _find_experiment_name(fp: Path) -> str | None:
            try:
                tree = ET.parse(str(fp))
                root = tree.getroot()
            except Exception:
                return None
            # Search for tag 'ExperimentName' regardless of namespace
            for elem in root.iter():
                tag = elem.tag.split('}', 1)[-1] if '}' in elem.tag else elem.tag
                if tag.lower() == 'experimentname':
                    txt = (elem.text or '').strip()
                    if txt:
                        return txt
            return None

        def _read_runinfo_cycles(run_name: str) -> tuple[dict[int, int] | None, str | None]:
            ri = run_root / str(run_name) / "RunInfo.xml"
            if not ri.exists():
                return None, f"RunInfo.xml not found for run '{run_name}' at {ri}"
            try:
                tree = ET.parse(str(ri))
                root = tree.getroot()
            except Exception as e:
                return None, f"RunInfo.xml parse failed for run '{run_name}': {e}"
            reads: dict[int, int] = {}
            for elem in root.iter():
                tag = elem.tag.split("}", 1)[-1] if "}" in elem.tag else elem.tag
                if tag.lower() != "read":
                    continue
                num_raw = (elem.attrib.get("Number") or "").strip()
                cyc_raw = (elem.attrib.get("NumCycles") or "").strip()
                if not (num_raw.isdigit() and cyc_raw.isdigit()):
                    continue
                reads[int(num_raw)] = int(cyc_raw)
            if not reads:
                return None, f"No <Read> entries found in RunInfo.xml for run '{run_name}'"
            return reads, None

        for rn in run_names:
            if not rn:
                continue
            rp = run_root / str(rn) / 'RunParameters.xml'
            if not rp.exists():
                xml_errors.append(f"RunParameters.xml not found for run '{rn}' at {rp}")
                continue
            exp = _find_experiment_name(rp)
            if not exp:
                xml_errors.append(f"ExperimentName not found in RunParameters.xml for run '{rn}'")
                continue
            reagent_kit = parse_reagent_kit_from_run_parameters(rp)
            if reagent_kit:
                reagent_kit_by_run_name[str(rn)] = reagent_kit
            if exp != effective_pool_code:
                xml_errors.append(f"Run '{rn}' ExperimentName='{exp}' does not match Pool_ID='{effective_pool_code}'")
            if is_mixed_upload:
                reads, runinfo_err = _read_runinfo_cycles(str(rn))
                if runinfo_err:
                    xml_errors.append(runinfo_err)
                    continue
                assert reads is not None
                run_read_cycles_by_name[str(rn)] = reads
                for needed in (1, 2, 3, 4):
                    if needed not in reads:
                        xml_errors.append(f"Run '{rn}' RunInfo.xml missing Read Number='{needed}'")
                if reads.get(2) != 17:
                    xml_errors.append(
                        f"Run '{rn}' Read Number='2' NumCycles must be 17 for Mixed (found {reads.get(2)})"
                    )

        if xml_errors:
            if is_mixed_upload:
                try:
                    existing_pool_id = db.execute(
                        text("SELECT id FROM mdx.pools WHERE pool_code=:c"),
                        {"c": effective_pool_code},
                    ).scalar()
                    mixed_det = _json.dumps(
                        {
                            "by": user.get("email") or "user",
                            "pool_code": effective_pool_code,
                            "action": "mixed_runinfo_validation_failed",
                            "errors": xml_errors,
                            "runs": run_names,
                        }
                    )
                    db.execute(
                        text(
                            "INSERT INTO mdx.audit_logs (user_id, entity_type, entity_id, action, details) "
                            "VALUES (:uid, 'pool', :eid, 'upload_mixed_runinfo_error', CAST(:det AS jsonb))"
                        ),
                        {"uid": user.get("id"), "eid": int(existing_pool_id or 0), "det": mixed_det},
                    )
                    db.commit()
                except Exception:
                    db.rollback()
            # Re-render home with an error popup and keep Upload tab selected
            sql = (
                """
                SELECT p.id, p.pool_code, p.name, p.status, p.pipeline, p.run_folder_id,
                       COALESCE(v.sample_count, 0) AS sample_count, v.last_run_at
                FROM mdx.pools p
                LEFT JOIN mdx.v_pool_summary v ON v.id = p.id
                ORDER BY p.pool_code
                LIMIT 50
                """
            )
            p_rows = db.execute(text(sql))
            pools = [dict(r._mapping) for r in p_rows]
            csrf = ensure_csrf_cookie(request)
            resp = templates.TemplateResponse(request, "home.html", {
                    "request": request,
                    "user": user,
                    "pools": pools,
                    "csrf_token": csrf,
                    "message": None,
                    "error_popup": "\n".join(xml_errors),
                    "select_tab": "upload",
                },
            )
            from ..security.csrf import CSRF_COOKIE_NAME as _CN
            resp.set_cookie(_CN, csrf, httponly=False, samesite="Lax")
            # End the read-only transaction to avoid idle-in-transaction workers.
            db.rollback()
            return resp
    except Exception:
        # Do not block import on unexpected exceptions here; continue
        pass

    # 2) If pool already exists, allow upload only if RUN_FOLDER_ID is blank
    prow = db.execute(
        text("SELECT id, run_folder_id FROM mdx.pools WHERE pool_code = :c"),
        {"c": effective_pool_code},
    ).mappings().first()
    if prow is not None:
        rf = (prow.get("run_folder_id") or "").strip() if isinstance(prow.get("run_folder_id"), str) else prow.get("run_folder_id")
        has_run = (rf is not None) and (rf != "")
        if has_run:
            # Re-render home with an error popup and keep Upload tab selected
            sql = (
                """
                SELECT p.id, p.pool_code, p.name, p.status, p.pipeline, p.run_folder_id,
                       COALESCE(v.sample_count, 0) AS sample_count, v.last_run_at
                FROM mdx.pools p
                LEFT JOIN mdx.v_pool_summary v ON v.id = p.id
                ORDER BY p.pool_code
                LIMIT 50
                """
            )
            p_rows = db.execute(text(sql))
            pools = [dict(r._mapping) for r in p_rows]
            csrf = ensure_csrf_cookie(request)
            resp = templates.TemplateResponse(request, "home.html", {
                    "request": request,
                    "user": user,
                    "pools": pools,
                    "csrf_token": csrf,
                    "message": None,
                    "error_popup": f"Pool '{effective_pool_code}' already has a RUN_FOLDER_ID ('{rf}'). Upload would be a duplicate run.",
                    "select_tab": "upload",
                },
            )
            from ..security.csrf import CSRF_COOKIE_NAME as _CN
            resp.set_cookie(_CN, csrf, httponly=False, samesite="Lax")
            # End the read-only transaction to avoid idle-in-transaction workers.
            db.rollback()
            return resp

    # Persist the HPC CSV now that validations passed.
    # Teaching note:
    # - Demultiplex CSV generation now happens after DB upsert and reads from SQL state,
    #   not from the incoming rows list.
    try:
        if 'pending_hpc_path' in locals() and pending_hpc_path is not None and pending_hpc_bytes is not None:
            if str(pending_hpc_path).lower().endswith(".hpc.csv"):
                pending_hpc_bytes = _rebuild_hpc_csv_bytes_from_rows(rows)
            pending_hpc_path.parent.mkdir(parents=True, exist_ok=True)
            with pending_hpc_path.open("wb") as fh:
                fh.write(pending_hpc_bytes)
            saved_path_str = str(pending_hpc_path)
    except Exception as e:
        sql = (
            """
            SELECT p.id, p.pool_code, p.name, p.status, p.pipeline, p.run_folder_id,
                   COALESCE(v.sample_count, 0) AS sample_count, v.last_run_at
            FROM mdx.pools p
            LEFT JOIN mdx.v_pool_summary v ON v.id = p.id
            ORDER BY p.pool_code
            LIMIT 50
            """
        )
        p_rows = db.execute(text(sql))
        pools = [dict(r._mapping) for r in p_rows]
        csrf = ensure_csrf_cookie(request)
        err_msg = f"Failed to write samplesheet artifact for {effective_pool_code}: {e}"
        resp = templates.TemplateResponse(request, "home.html", {
                "request": request,
                "user": user,
                "pools": pools,
                "csrf_token": csrf,
                "message": None,
                "error_popup": err_msg,
                "select_tab": "upload",
            },
        )
        from ..security.csrf import CSRF_COOKIE_NAME as _CN
        resp.set_cookie(_CN, csrf, httponly=False, samesite="Lax")
        # End the read-only transaction to avoid idle-in-transaction workers.
        db.rollback()
        return resp

    # End the validation transaction and open a clean write transaction.
    # Teaching note: this prevents "idle in transaction" workers if we return early.
    db.rollback()
    with db.begin():
        # 3) Upsert pool by effective code and record pipeline selection on the current pool row
        pid = db.execute(
            text("INSERT INTO mdx.pools (pool_code, name) VALUES (:c,:n) ON CONFLICT (pool_code) DO NOTHING RETURNING id"),
            {"c": effective_pool_code, "n": effective_pool_code},
        ).scalar()
        if pid is None:
            pid = db.execute(text("SELECT id FROM mdx.pools WHERE pool_code=:c"), {"c": effective_pool_code}).scalar_one()
        target_pool_id = int(pid)

        # Update pipeline label on this pool and ensure status is 'sequencing'
        db.execute(
            text("UPDATE mdx.pools SET pipeline=:p, status='sequencing'::mdx.pool_status WHERE id=:pid"),
            {"p": pipeline_type, "pid": target_pool_id},
        )
        # Ensure name is set (match pool_code) if absent
        db.execute(
            text("UPDATE mdx.pools SET name=pool_code WHERE id=:pid AND (name IS NULL OR name='')"),
            {"pid": target_pool_id},
        )

        # Panels (parse base name + version from vpanel string; default version 1.0)
        import re as _pre
        panels: dict[str, int] = {}
        distinct_panels = sorted({r.get("vpanel") for r in rows if r.get("vpanel")})
        for vp in distinct_panels:
            raw = (vp or "").strip()
            base = raw
            ver = None
            m = _pre.search(r"(?i)\s*v\s*([0-9]+(?:\.[0-9]+)?)\s*$", base)
            if m:
                ver = m.group(1)
                base = _pre.sub(r"(?i)\s*v\s*[0-9]+(?:\.[0-9]+)?\s*$", "", base).strip()
            ver = ver or "1.0"
            p = db.execute(
                text("INSERT INTO mdx.panels (ngs_panel, name, version) VALUES (:p,:p,:v) ON CONFLICT (ngs_panel, version) DO NOTHING RETURNING id"),
                {"p": base or raw, "v": ver},
            ).scalar()
            if p is None:
                p = db.execute(text("SELECT id FROM mdx.panels WHERE ngs_panel=:p AND version=:v"), {"p": base or raw, "v": ver}).scalar_one()
            panels[vp] = int(p)

        # Runs (tag with chosen pipeline)
        run_ids: dict[str, int] = {}
        for rn in run_names:
            sub = [r for r in rows if r.get("run_id") == rn]
            sub_panels = sorted({r.get("vpanel") for r in sub if r.get("vpanel")})
            panel_id = panels.get(sub_panels[0]) if len(sub_panels) == 1 else None
            rid = db.execute(
                text(
                    """
                    INSERT INTO mdx.runs (run_name, set_up_date, pool_id, pipeline, panel_id, analysed)
                    VALUES (:r, NOW(), :pool, :pipe, :panel, TRUE)
                    ON CONFLICT (run_name) DO NOTHING
                    RETURNING id
                    """
                ),
                {"r": rn, "pool": target_pool_id, "pipe": pipeline_type, "panel": panel_id},
            ).scalar()
            if rid is None:
                rid = db.execute(text("SELECT id FROM mdx.runs WHERE run_name=:r"), {"r": rn}).scalar_one()
            run_ids[rn] = int(rid)
            # Ensure run is associated to this pool even if it existed already
            db.execute(
                text("UPDATE mdx.runs SET pool_id=:p WHERE run_name=:r AND (pool_id IS DISTINCT FROM :p)"),
                {"p": target_pool_id, "r": rn},
            )
            # Denormalized pointer on pool to this run (latest seen wins)
            db.execute(text("UPDATE mdx.pools SET run_folder_id=:rf WHERE id=:pid AND (run_folder_id IS DISTINCT FROM :rf)"), {"rf": rn, "pid": target_pool_id})
            reagent_kit = reagent_kit_by_run_name.get(str(rn))
            if reagent_kit:
                db.execute(
                    text(
                        """
                        UPDATE mdx.interop_run_summary
                        SET reagent_kit = :reagent_kit
                        WHERE run_folder = :run_folder
                          AND reagent_kit IS DISTINCT FROM :reagent_kit
                        """
                    ),
                    {"run_folder": rn, "reagent_kit": reagent_kit},
                )

        def _sample_key(row: dict) -> tuple[str, str]:
            run_name = str(row.get("run_id") or "").strip()
            sample_name = str(row.get("samp_name") or row.get("samp_id") or "").strip()
            return run_name, sample_name

        def _parse_lane_values(raw: str | None) -> list[int]:
            import re as _re_lane
            txt = (raw or "").strip()
            if not txt:
                return []
            vals: list[int] = []
            # Accept simple forms like "1", "L001", "1;2", "1,2"
            for part in _re_lane.split(r"[,\s;|]+", txt):
                p = (part or "").strip()
                if not p:
                    continue
                p_up = p.upper()
                if p_up.startswith("L") and p_up[1:].isdigit():
                    p = p_up[1:]
                if p.isdigit():
                    try:
                        vals.append(int(p))
                    except Exception:
                        continue
            return sorted(set(vals))

        # Aggregate lane tags by sample so lane-split rows can be stored on one sample record.
        lane_values_by_sample: dict[tuple[str, str], set[int]] = {}
        lane_column_seen = False
        for rr in rows:
            if "lane" not in rr:
                continue
            lane_column_seen = True
            parsed = _parse_lane_values(rr.get("lane"))
            if not parsed:
                continue
            key = _sample_key(rr)
            if key not in lane_values_by_sample:
                lane_values_by_sample[key] = set()
            lane_values_by_sample[key].update(parsed)

        # Samples
        inserted = 0
        for r in rows:
            rn = r.get("run_id")
            rid = run_ids.get(rn)
            if not rid:
                continue
            msid = r.get("samp_id")
            ngs = r.get("samp_name") or msid
            # Keep pages import parity with API import for technical classification.
            # Use explicit primary/secondary ids so 25S/26S checks only apply to
            # the secondary (display/NGS) identifier.
            vpanel_raw = (r.get("vpanel") or "").strip()
            is_external = is_technical_sample(
                primary_sample_id=msid,
                secondary_sample_id=ngs,
                vpanel=vpanel_raw,
            )
            tumour_type = r.get("tumour_type") or None
            # tumour_content is optional numeric
            tc = None
            try:
                tc_raw = r.get("tumour_content")
                tc = float(tc_raw) if tc_raw not in (None, "") else None
            except Exception:
                tc = None

            exists = db.execute(text("SELECT 1 FROM mdx.samples WHERE run_id=:run AND ngs_sample_name=:ngs LIMIT 1"), {"run": rid, "ngs": ngs}).first()
            if exists:
                continue
            is_wgs_override = is_somatic_upload and is_somatic_wgs_override_row(
                r.get("seq_type"),
                r.get("target_bed"),
                r.get("vpanel"),
            )
            # Resolve vpanel_id from provided vpanel string using target_bed panel context.
            vpanel_id_val = None
            vpanel_vaf_val = None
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

            # Prefer virtual panel VAF when available so thresholds match the
            # selected panel definition; use CSV value only as fallback.
            mf_csv = (r.get("min_freq") if isinstance(r.get("min_freq"), str) else None)
            desired_min_freq = None
            try:
                if vpanel_vaf_val is not None:
                    desired_min_freq = float(vpanel_vaf_val)
                elif mf_csv is not None and mf_csv.strip() != "":
                    desired_min_freq = float(mf_csv)
            except Exception:
                desired_min_freq = None

            # Build metadata: capture all fields not mapped to typed columns; include empty values
            used_keys = {
                "run_id","pool_id","proj_id","samp_id","samp_name","tumour_type","tumour_content",
                "vpanel","target_bed","vpanel_id","lane","__line_number"
            }
            md: dict[str, object] = {}
            orig_map = r.get("__orig_headers") or {}
            for k, v in r.items():
                if k == "__orig_headers" or k in used_keys:
                    continue
                md[k] = {
                    "value": sanitize_metadata_value(v),
                    "source": orig_map.get(k, k),
                    "source_norm": k,
                }
            lanes_for_sample = sorted(lane_values_by_sample.get(_sample_key(r), set()))
            md["lane_specific"] = bool(lane_column_seen and len(lanes_for_sample) > 0)
            md["lanes"] = lanes_for_sample
            if is_wgs_override:
                md["workflow_override"] = "WGS"

            db.execute(
                text(
                    """
                    INSERT INTO mdx.samples (
                      run_id, pool_id, molecular_sample_id, ngs_sample_name, sample_name_t,
                      tumour_type, tumour_content, min_freq, external, status, analysed, vpanel, vpanel_id, target_bed, metadata
                    ) VALUES (:run, :pool, :msid, :ngs, :ngs, :tt, :tc, :min_freq, :external, 'processing', TRUE, :vpanel, :vpanel_id, :tbed, CAST(:metadata AS jsonb))
                    """
                ),
                {
                    "run": rid,
                    "pool": target_pool_id,
                    "msid": msid,
                    "ngs": ngs,
                    "tt": tumour_type,
                    "tc": tc,
                    "min_freq": desired_min_freq,
                    "external": is_external,
                    "vpanel": vpanel_raw or None,
                    "vpanel_id": int(vpanel_id_val) if vpanel_id_val else None,
                    "tbed": r.get("target_bed") or None,
                    "metadata": _json.dumps(md),
                },
            )
            inserted += 1

        # Build demultiplex file from SQL-backed sample state (source of truth).
        dm_root = Path(get_settings().samplesheets_root)
        dm_root.mkdir(parents=True, exist_ok=True)
        dm_path = dm_root / f"{effective_pool_code}.demultiplex.csv"

        rows_for_demux = db.execute(
            text(
                """
                SELECT s.id, s.molecular_sample_id, s.ngs_sample_name, s.metadata, r.run_name
                FROM mdx.samples s
                LEFT JOIN mdx.runs r ON r.id = s.run_id
                WHERE s.pool_id = :pid
                ORDER BY s.id
                """
            ),
            {"pid": target_pool_id},
        ).mappings().all()

        def _meta_dict(raw_md):
            if isinstance(raw_md, dict):
                return raw_md
            if isinstance(raw_md, str):
                try:
                    return _json.loads(raw_md)
                except Exception:
                    return {}
            return {}

        def _meta_value(md: dict, key: str) -> str:
            val = md.get(key)
            if isinstance(val, dict):
                return str(val.get("value") or "").strip()
            if val is None:
                return ""
            return str(val).strip()

        demux_records: list[dict[str, object]] = []
        for rec in rows_for_demux:
            md = _meta_dict(rec.get("metadata"))
            sid = (
                str(rec.get("molecular_sample_id") or "").strip()
                or str(rec.get("ngs_sample_name") or "").strip()
                or str(rec.get("id"))
            )
            if not sid:
                continue
            demux_records.append(
                {
                    "sample_id": sid,
                    "index": _meta_value(md, "index"),
                    "index2": _meta_value(md, "index2"),
                    "index_id": _meta_value(md, "index_id"),
                    "umi": _meta_value(md, "umi"),
                    "run_name": str(rec.get("run_name") or ""),
                    # lane metadata is stored now for future lane-aware demultiplex output.
                    "lane_specific": bool(md.get("lane_specific")),
                    "lanes": (md.get("lanes") if isinstance(md.get("lanes"), list) else []),
                }
            )

        def _normalize_lane_value(v: object) -> str:
            try:
                if isinstance(v, int):
                    return str(v)
                txt = str(v or "").strip()
                if not txt:
                    return ""
                up = txt.upper()
                if up.startswith("L") and up[1:].isdigit():
                    return up[1:]
                if txt.isdigit():
                    return txt
            except Exception:
                return ""
            return ""

        def _resolve_override_cycles(rr: dict[str, object]) -> str:
            # Mixed override cycles are derived from RunInfo.xml:
            # Y<read1>;I8(U9|N9);I<read3>;Y<read4>
            # Upload-time validation enforces read2 == 17 for mixed.
            default_cycles = "Y151;I8N9;I8;Y151"
            run_name = str(rr.get("run_name") or "").strip()
            run_reads = run_read_cycles_by_name.get(run_name, {})
            r1 = int(run_reads.get(1, 151))
            r3 = int(run_reads.get(3, 8))
            r4 = int(run_reads.get(4, r1))
            umi_val = str(rr.get("umi") or "").strip().upper()
            index_id_val = str(rr.get("index_id") or "").strip().upper()
            if "IDT" in umi_val and "UMI" in index_id_val:
                i1_token = "I8U9"
            else:
                i1_token = "I8N9"
            try:
                return f"Y{r1};{i1_token};I{r3};Y{r4}"
            except Exception:
                return default_cycles

        def _expand_demux_rows(records: list[dict[str, object]]) -> tuple[list[list[str]], bool]:
            out_rows: list[list[str]] = []
            include_lane_col = False
            for rr in records:
                sample_id = str(rr.get("sample_id") or "")
                index = str(rr.get("index") or "")
                index2 = str(rr.get("index2") or "")
                override_cycles = _resolve_override_cycles(rr)
                lane_vals_raw = rr.get("lanes") if isinstance(rr.get("lanes"), list) else []
                lane_vals = [lv for lv in (_normalize_lane_value(x) for x in lane_vals_raw) if lv]
                lane_vals = sorted(set(lane_vals), key=lambda x: int(x) if x.isdigit() else x)
                if lane_vals:
                    include_lane_col = True
                    for lane in lane_vals:
                        out_rows.append([sample_id, index, index2, override_cycles, lane])
                else:
                    out_rows.append([sample_id, index, index2, override_cycles, ""])
            return out_rows, include_lane_col

        def _write_standard_demultiplex_csv(path: Path) -> None:
            with path.open("w", newline="", encoding="utf-8") as fh:
                fh.write("[Header]\n")
                fh.write("FileFormatVersion,2\n")
                fh.write("[BCLConvert_Settings]\n")
                fh.write("AdapterBehavior,trim\n")
                fh.write("AdapterRead1,GATCGGAAGAGCACACGTCTGAACTCCAGTCACATCTCGTATGCCGTCTTCTGCTTG+AATGATACGGCGACCACCGAGATCTACACTCTTTCCCTACACGACGCTCTTCCGATCT\n")
                fh.write("AdapterRead2,AATGATACGGCGACCACCGAGATCTACACACACTCTTTCCCTACACGACGCTCTTCCGATCT\n")
                fh.write("[BCLConvert_Data]\n")
                fh.write("Sample_ID,index,index2\n")
                for rr in demux_records:
                    fh.write(f"{rr.get('sample_id') or ''},{rr.get('index') or ''},{rr.get('index2') or ''}\n")

        def _write_cfdna_demultiplex_csv(path: Path) -> None:
            # cfDNA-specific demultiplex structure.
            override_cycles_default = "Y101;I8U9;I8;Y101"
            rows_out: list[list[str]] = []
            include_lane = False
            for rr in demux_records:
                sample_id = str(rr.get("sample_id") or "")
                index = str(rr.get("index") or "")
                index2 = str(rr.get("index2") or "")
                lane_vals_raw = rr.get("lanes") if isinstance(rr.get("lanes"), list) else []
                lane_vals = [lv for lv in (_normalize_lane_value(x) for x in lane_vals_raw) if lv]
                lane_vals = sorted(set(lane_vals), key=lambda x: int(x) if x.isdigit() else x)
                if lane_vals:
                    include_lane = True
                    for lane in lane_vals:
                        rows_out.append([sample_id, index, index2, override_cycles_default, lane])
                else:
                    rows_out.append([sample_id, index, index2, override_cycles_default, ""])
            with path.open("w", newline="", encoding="utf-8") as fh:
                # Keep explicit row text so OverrideCycles stays unquoted.
                fh.write("[Header],,,\n")
                fh.write("FileFormatVersion,2,,\n")
                fh.write("[BCLConvert_Settings],,,\n")
                fh.write("AdapterBehavior,trim,,\n")
                fh.write("AdapterRead1,GATCGGAAGAGCACACGTCTGAACTCCAGTCACATCTCGTATGCCGTCTTCTGCTTG+AATGATACGGCGACCACCGAGATCTACACTCTTTCCCTACACGACGCTCTTCCGATCT,,\n")
                fh.write("AdapterRead2,AATGATACGGCGACCACCGAGATCTACACACACTCTTTCCCTACACGACGCTCTTCCGATCT,,\n")
                fh.write("[BCLConvert_Data],,,\n")
                if include_lane:
                    fh.write("Sample_ID,index,index2,OverrideCycles,lane\n")
                else:
                    fh.write("Sample_ID,index,index2,OverrideCycles\n")
                for row_out in rows_out:
                    if include_lane:
                        fh.write(",".join(row_out) + "\n")
                    else:
                        fh.write(",".join(row_out[:4]) + "\n")

        def _write_mixed_demultiplex_csv(path: Path) -> None:
            rows_out, include_lane = _expand_demux_rows(demux_records)
            with path.open("w", newline="", encoding="utf-8") as fh:
                fh.write("[Header]\n")
                fh.write("FileFormatVersion,2\n")
                fh.write("[BCLConvert_Settings]\n")
                fh.write("AdapterBehavior,trim\n")
                fh.write("AdapterRead1,GATCGGAAGAGCACACGTCTGAACTCCAGTCACATCTCGTATGCCGTCTTCTGCTTG+AATGATACGGCGACCACCGAGATCTACACTCTTTCCCTACACGACGCTCTTCCGATCT\n")
                fh.write("AdapterRead2,AATGATACGGCGACCACCGAGATCTACACACACTCTTTCCCTACACGACGCTCTTCCGATCT\n")
                fh.write("[BCLConvert_Data]\n")
                if include_lane:
                    fh.write("Sample_ID,index,index2,OverrideCycles,lane\n")
                else:
                    fh.write("Sample_ID,index,index2,OverrideCycles\n")
                for row_out in rows_out:
                    if include_lane:
                        fh.write(",".join(row_out) + "\n")
                    else:
                        fh.write(",".join(row_out[:4]) + "\n")

        pipeline_lc = (pipeline_type or "").strip().lower()
        if pipeline_lc == "cfdna":
            _write_cfdna_demultiplex_csv(dm_path)
        elif pipeline_lc == "mixed":
            _write_mixed_demultiplex_csv(dm_path)
        else:
            _write_standard_demultiplex_csv(dm_path)

        # Audit
        det_obj = {
            "filename": file.filename,
            "pipeline": pipeline_type,
            "rows": len(rows),
            "runs": len(run_names),
            "effective_pool": effective_pool_code,
            "by": user.get("email") or "user",
        }
        if saved_path_str:
            det_obj["saved_path"] = saved_path_str
        if 'original_epic_path' in locals() and original_epic_path:
            det_obj["epic_original_path"] = original_epic_path
        det = _json.dumps(det_obj)
        db.execute(
            text("INSERT INTO mdx.audit_logs (user_id, entity_type, entity_id, action, details) VALUES (:uid, 'pool', :pid, 'upload_samplesheet', CAST(:det AS jsonb))"),
            {"uid": user.get("id"), "pid": target_pool_id, "det": det},
        )

    from fastapi.responses import RedirectResponse
    redirect_url = f"{request.url_for('home')}?msg=uploaded"
    if mcodes_summary and (mcodes_summary.checked or 0) > 0 and (mcodes_summary.failed or 0) > 0:
        redirect_url += f"&mcodes_failed={int(mcodes_summary.failed)}&mcodes_checked={int(mcodes_summary.checked)}"
    return RedirectResponse(url=redirect_url, status_code=303)
