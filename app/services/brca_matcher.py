from __future__ import annotations

"""
BRCA blend matching service.

Teaching note:
- Keep this parser/matcher isolated from routes so it can be reused by:
  1) server-rendered pages
  2) API endpoints
  3) CLI/debug scripts
- Matching strategy is intentionally layered:
  - exact (gene + position + variant)
  - normalized-variant (handles c.5073delA vs c.5073del)
  - position fallback (gene + position) when variant text differs
"""

from dataclasses import dataclass
import csv
from pathlib import Path
import re
from typing import Optional

from sqlalchemy import text
from sqlalchemy.orm import Session


_REPORT_SUFFIX = ".vcf.vaf.report"
_ALT_FREQ_SUFFIX = ".AltFreq"
_ALT_DEPTH_SUFFIX = ".AltDepth"
_DEPTH_SUFFIX = ".Depth"
_VARIANT_TAIL_BASE_RE = re.compile(r"(del|dup)[ACGT]$", re.IGNORECASE)


@dataclass(frozen=True)
class BRCAMatchRow:
    pipeline_type: str
    gene: str
    position: str
    table_variant: str
    report_variant: Optional[str]
    vaf: Optional[str]
    depth: Optional[str]
    alt_depth: Optional[str]
    expected_frequency_text: Optional[str]
    low_text: Optional[str]
    high_text: Optional[str]
    match_strategy: str  # exact|normalized_variant|position|position_ambiguous|missing
    matched: bool


@dataclass(frozen=True)
class BRCAMatchResult:
    pool_code: str
    pipeline_type: str
    report_file: str
    sample_id_hint: str
    selected_altfreq_column: Optional[str]
    column_contains_sample_id: bool
    rows: list[BRCAMatchRow]


def _normalize_pipeline_type(raw: str | None) -> str:
    txt = (raw or "").strip().lower()
    if txt in ("somatic", "germline"):
        return txt
    if "somatic" in txt:
        return "somatic"
    if "germline" in txt:
        return "germline"
    return ""


def _normalize_variant(variant: str | None) -> str:
    txt = (variant or "").strip()
    # Common notation drift between table/report:
    # c.5073delA -> c.5073del ; c.8021dupA -> c.8021dup
    return _VARIANT_TAIL_BASE_RE.sub(r"\1", txt)


def _sample_id_from_report_name(report_file: Path) -> str:
    name = report_file.name
    if name.endswith(_REPORT_SUFFIX):
        return name[: -len(_REPORT_SUFFIX)]
    return report_file.stem


def _pick_sample_column(headers: list[str], sample_id_hint: str) -> tuple[Optional[str], bool]:
    altfreq_cols = [h for h in headers if h.endswith(_ALT_FREQ_SUFFIX)]
    for c in altfreq_cols:
        if sample_id_hint and sample_id_hint in c:
            return c, True
    if altfreq_cols:
        return altfreq_cols[0], bool(sample_id_hint and sample_id_hint in altfreq_cols[0])
    return None, False


def match_brca_rows_for_report(db: Session, pool_code: str, report_file: Path) -> BRCAMatchResult:
    """Match BRCA reference rows to a pool sample report file.

    Returns one output row per BRCA reference record for the pool pipeline type.
    """
    pool_pipeline = db.execute(
        text("SELECT pipeline FROM mdx.pools WHERE pool_code=:pc"),
        {"pc": pool_code},
    ).scalar()
    pipeline_type = _normalize_pipeline_type(pool_pipeline)
    if pipeline_type not in ("somatic", "germline"):
        raise ValueError(
            f"Could not infer pipeline type for pool {pool_code!r}; got {pool_pipeline!r}"
        )

    refs = db.execute(
        text(
            """
            SELECT
              pipeline_type,
              gene,
              variant,
              genomic_coordinates,
              expected_frequency_text,
              low_text,
              high_text
            FROM mdx.brca_reference
            WHERE pipeline_type = :pt
            ORDER BY gene, variant, genomic_coordinates
            """
        ),
        {"pt": pipeline_type},
    ).mappings().all()

    if not report_file.exists():
        raise FileNotFoundError(f"Report file not found: {report_file}")

    sample_id_hint = _sample_id_from_report_name(report_file)
    with report_file.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh, delimiter="\t")
        headers = list(reader.fieldnames or [])
        selected_altfreq_col, contains_hint = _pick_sample_column(headers, sample_id_hint)
        selected_base = (
            selected_altfreq_col[: -len(_ALT_FREQ_SUFFIX)] if selected_altfreq_col else ""
        )

        # Keep first-seen row per key for determinism.
        by_exact: dict[tuple[str, str, str], dict] = {}
        by_norm: dict[tuple[str, str, str], dict] = {}
        by_gene_pos: dict[tuple[str, str], list[dict]] = {}
        for row in reader:
            gene = (row.get("Gene Name") or "").strip().upper()
            pos = (row.get("Position") or "").strip()
            var = (row.get("HGVS") or "").strip()
            if not gene or not pos or not var:
                continue
            k_exact = (gene, pos, var)
            k_norm = (gene, pos, _normalize_variant(var))
            k_pos = (gene, pos)
            if k_exact not in by_exact:
                by_exact[k_exact] = row
            if k_norm not in by_norm:
                by_norm[k_norm] = row
            by_gene_pos.setdefault(k_pos, []).append(row)

    out_rows: list[BRCAMatchRow] = []
    for ref in refs:
        gene = (ref.get("gene") or "").strip().upper()
        pos = (ref.get("genomic_coordinates") or "").strip()
        table_variant = (ref.get("variant") or "").strip()
        k_exact = (gene, pos, table_variant)
        k_norm = (gene, pos, _normalize_variant(table_variant))
        k_pos = (gene, pos)

        report_row: Optional[dict] = None
        strategy = "missing"

        if k_exact in by_exact:
            report_row = by_exact[k_exact]
            strategy = "exact"
        elif k_norm in by_norm:
            report_row = by_norm[k_norm]
            strategy = "normalized_variant"
        else:
            pos_rows = by_gene_pos.get(k_pos, [])
            if len(pos_rows) == 1:
                report_row = pos_rows[0]
                strategy = "position"
            elif len(pos_rows) > 1:
                # Keep deterministic behavior; UI can show this as a caution.
                report_row = pos_rows[0]
                strategy = "position_ambiguous"

        report_variant = (report_row.get("HGVS") or "").strip() if report_row else None
        vaf = (report_row.get(selected_altfreq_col) or "").strip() if (report_row and selected_altfreq_col) else None
        depth_key = f"{selected_base}{_DEPTH_SUFFIX}" if selected_base else ""
        alt_depth_key = f"{selected_base}{_ALT_DEPTH_SUFFIX}" if selected_base else ""
        depth = (report_row.get(depth_key) or "").strip() if (report_row and depth_key) else None
        alt_depth = (report_row.get(alt_depth_key) or "").strip() if (report_row and alt_depth_key) else None

        out_rows.append(
            BRCAMatchRow(
                pipeline_type=pipeline_type,
                gene=gene,
                position=pos,
                table_variant=table_variant,
                report_variant=report_variant,
                vaf=vaf,
                depth=depth,
                alt_depth=alt_depth,
                expected_frequency_text=(
                    (ref.get("expected_frequency_text") or "").strip() or None
                ),
                low_text=((ref.get("low_text") or "").strip() or None),
                high_text=((ref.get("high_text") or "").strip() or None),
                match_strategy=strategy,
                matched=bool(report_row),
            )
        )

    return BRCAMatchResult(
        pool_code=pool_code,
        pipeline_type=pipeline_type,
        report_file=str(report_file),
        sample_id_hint=sample_id_hint,
        selected_altfreq_column=selected_altfreq_col,
        column_contains_sample_id=contains_hint,
        rows=out_rows,
    )
