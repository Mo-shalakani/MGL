from __future__ import annotations

"""
Shared vPanel genelist export helpers.

Teaching note:
- Keep filesystem fan-out in one place so the API status flow and the page
  processing flow stay aligned.
- We mirror into both the analysis tree and the report tree because downstream
  consumers read from different mounts in different environments.
"""

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from ..config import get_settings
from ..vpanel_labels import preferred_vpanel_export_label


@dataclass(frozen=True)
class VPanelGenelistFileResult:
    sample: str
    ok: bool
    error: str | None = None
    analysis_path: str | None = None
    report_path: str | None = None


@dataclass(frozen=True)
class VPanelGenelistExportSummary:
    pool_code: str
    analysis_output_dir: Path
    report_output_dir: Path
    reports_output_dir: Path
    rows: list[VPanelGenelistFileResult]

    @property
    def count(self) -> int:
        return len(self.rows)

    @property
    def files_written(self) -> int:
        return sum(1 for row in self.rows if row.ok)

    @property
    def failed_count(self) -> int:
        return sum(1 for row in self.rows if not row.ok)

    @property
    def failures(self) -> list[dict[str, str]]:
        return [
            {"sample": row.sample, "error": row.error or ""}
            for row in self.rows
            if not row.ok
        ]


def _sample_export_id(row: dict[str, Any]) -> str:
    return (
        (row.get("molecular_sample_id") or "").strip()
        or (row.get("ngs_sample_name") or "").strip()
        or str(row.get("id") or "")
    )


def _vpanel_export_label(row: dict[str, Any]) -> str:
    """Build a stable label for the genelist filename."""
    name = (row.get("vp_name") or "").strip()
    ver = (row.get("vp_version") or "").strip()
    txt = (row.get("vpanel_text") or "").strip()
    # Explicit operational exception:
    # RMH200SolidHRD is versioned in our DB, but the external filesystem
    # contract wants the bare panel token with no version suffix.
    if name == "RMH200SolidHRD":
        return "RMH200SolidHRD"
    # Explicit operational exception:
    # This Lung panel keeps the version in the DB, but the export contract
    # wants the external filename without the trailing v1.0 token.
    if txt == "Lungv3.0Extendedv1.0":
        return "Lungv3.0Extended"
    if name and ver:
        label = f"{name}v{ver}"
    elif re.search(r"(?i)\bv\d", txt):
        label = txt
    else:
        label = txt or "vpanel"
    label = re.sub(r"\s+", "", label)
    return preferred_vpanel_export_label(name, ver, label)


def _vpanel_export_label_variants(label: str) -> list[str]:
    """Return filename-safe label variants for case-sensitive duplicate exports.

    Teaching note:
    - We keep the original label first so existing consumers still find the
      lowercase `v` form they already expect.
    - We only emit a second variant when the label actually contains the
      version separator token, which keeps alias-style labels unchanged.
    """
    variants = [label]
    match = re.match(r"^(.*?)([vV])([0-9].*)$", label)
    if match:
        swapped = f"{match.group(1)}{'V' if match.group(2) == 'v' else 'v'}{match.group(3)}"
        if swapped != label:
            variants.append(swapped)
    return variants


def _remove_existing_genelist_files(output_dir: Path) -> int:
    """Remove stale `.genelist` files before writing a fresh export.

    Teaching note:
    - We only remove files matching the export suffix, so any unrelated
      artifacts in the same directory are preserved.
    - This keeps re-runs deterministic when a pool is exported multiple times
      after sample assignments have changed.
    """
    removed = 0
    if not output_dir.exists():
        return removed
    for path in output_dir.glob("*.genelist"):
        if path.is_file():
            path.unlink()
            removed += 1
    return removed


def _write_genelist_copy(target_path: Path, genes: list[Any]) -> None:
    """Write one genelist file.

    Teaching note:
    - We keep the file body intentionally simple: one gene symbol per line.
    - The helper is shared by all mirror locations so the content stays identical
      everywhere the downstream workflow expects to read it.
    """
    with target_path.open("w", encoding="utf-8") as fh:
        for gene in genes:
            gene_txt = str(gene).strip()
            if gene_txt:
                fh.write(gene_txt + "\n")


def export_pool_vpanel_genelists(
    db: Session,
    pool_id: int,
    pool_code: str,
    settings=None,
) -> VPanelGenelistExportSummary:
    """Write one genelist file per sample to both export roots.

    Teaching note:
    - The mirrored report-tree copy is intentional: some downstream jobs read
      from the analysis mount, while others read from the 001.reports tree.
    """
    settings = settings or get_settings()
    analysis_output_dir = Path(settings.analysis_root) / str(pool_code) / "vPanels"
    report_output_dir = (
        Path(settings.report_formatter_root.rstrip("/")) / "001.reports" / str(pool_code) / "vPanels"
    )
    # Mirror the same export payload into the broader report tree as well.
    # Some local workflows consume the vPanels mirror, while others expect the
    # shared Reports directory to contain the same artifacts.
    reports_output_dir = (
        Path(settings.report_formatter_root.rstrip("/")) / "001.reports" / str(pool_code) / "Reports"
    )

    analysis_output_dir.mkdir(parents=True, exist_ok=True)
    report_output_dir.mkdir(parents=True, exist_ok=True)
    reports_output_dir.mkdir(parents=True, exist_ok=True)
    _remove_existing_genelist_files(analysis_output_dir)
    _remove_existing_genelist_files(report_output_dir)
    _remove_existing_genelist_files(reports_output_dir)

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

    results: list[VPanelGenelistFileResult] = []
    for row in rows:
        sample_id = _sample_export_id(row)
        vlabel = _vpanel_export_label(row)
        genes = row.get("vp_genes") or []
        if not isinstance(genes, (list, tuple)):
            try:
                genes = list(genes)
            except Exception:
                genes = [genes]

        label_variants = _vpanel_export_label_variants(vlabel)
        analysis_paths = [analysis_output_dir / f"{sample_id}.{variant}.genelist" for variant in label_variants]
        report_paths = [report_output_dir / f"{sample_id}.{variant}.genelist" for variant in label_variants]
        reports_paths = [reports_output_dir / f"{sample_id}.{variant}.genelist" for variant in label_variants]

        errors: list[str] = []
        for target_name, target_paths in (
            ("analysis", analysis_paths),
            ("reports-mirror", report_paths),
            ("reports-tree", reports_paths),
        ):
            for target_path in target_paths:
                try:
                    _write_genelist_copy(target_path, genes)
                except Exception as exc:
                    errors.append(f"{target_name}:{target_path.name}:{exc}")

        results.append(
            VPanelGenelistFileResult(
                sample=sample_id,
                ok=not errors,
                error="; ".join(errors) if errors else None,
                analysis_path=str(analysis_paths[0]) if analysis_paths else None,
                report_path=str(report_paths[0]) if report_paths else None,
            )
        )

    return VPanelGenelistExportSummary(
        pool_code=str(pool_code),
        analysis_output_dir=analysis_output_dir,
        report_output_dir=report_output_dir,
        reports_output_dir=reports_output_dir,
        rows=results,
    )
