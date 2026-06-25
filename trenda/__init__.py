"""
TrendA pipeline entry points.

Teaching note:
- The original TrendA scripts are kept together in this package so MarsGenLab
  can serve the generated HTML and regenerate it from one checkout.
- Each step writes its intermediate CSV into ``TRENDA_OUTPUT_ROOT``. By default
  that is this ``trenda/`` folder, which keeps the generated pages beside the
  source that produced them.
"""

from __future__ import annotations

import os
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parent
DEFAULT_RUN_PATTERNS = ["*_LH00575_*_*"]


def _first_env(*names: str, default: str) -> str:
    """Return the first non-empty environment value from ``names``."""
    for name in names:
        value = os.getenv(name)
        if value:
            return value
    return default


def output_root() -> Path:
    """Return the directory where TrendA writes CSV and HTML artifacts."""
    root = Path(os.getenv("TRENDA_OUTPUT_ROOT", str(PACKAGE_ROOT)))
    root.mkdir(parents=True, exist_ok=True)
    return root


def _output_path(filename: str) -> Path:
    return output_root() / filename


def directory_search(runs_root: str | os.PathLike[str] | None = None) -> Path:
    """Find LH00575 run folders and write ``filtered_directories.csv``."""
    from .directory_search import search_tool

    data_path_parameter = str(
        runs_root
        or _first_env(
            "TRENDA_RUNS_ROOT",
            "INTEROP_ROOT",
            "RUNS_WATCH_ROOT",
            default="/data/runs",
        )
    )
    output_file = _output_path("filtered_directories.csv")
    search_tool(data_path_parameter, DEFAULT_RUN_PATTERNS, str(output_file))
    return output_file


def initial_metrics() -> Path:
    """Extract InterOp metrics into ``Total_summary.csv``."""
    from .metrics_search import process_run_metrics

    input_csv = _output_path("filtered_directories.csv")
    output_csv = _output_path("Total_summary.csv")
    process_run_metrics(str(input_csv), str(output_csv))
    return output_csv


def tidy_metrics() -> Path:
    """Clean extracted metrics into ``cleaned_file.csv``."""
    from .data_tidy import clean_file

    input_file = _output_path("Total_summary.csv")
    output_file = _output_path("cleaned_file.csv")
    clean_file(str(input_file), str(output_file))
    return output_file


def database_export() -> Path:
    """Export MGL database state into TrendA's cleaned CSV."""
    from .mgl_database import export_trenda_csv_from_mgl

    cleaned_csv = _output_path("cleaned_file.csv")
    total_summary_csv = _output_path("Total_summary.csv")
    return export_trenda_csv_from_mgl(
        cleaned_csv,
        total_summary_csv=total_summary_csv,
    )


def website() -> tuple[Path, Path, Path]:
    """Generate the static TrendA pages served by MarsGenLab."""
    from .website import main as build_website

    return build_website(output_dir=output_root())


def run_filesystem_pipeline() -> tuple[Path, Path, Path]:
    """Run the legacy TrendA workflow from run discovery to static pages."""
    directory_search()
    initial_metrics()
    tidy_metrics()
    return website()


def run_all(source: str | None = None) -> tuple[Path, Path, Path]:
    """Run TrendA from MGL DB by default, with legacy file mode available."""
    selected_source = (source or os.getenv("TRENDA_SOURCE") or "database").strip().lower()
    if selected_source in {"database", "db", "mgl"}:
        database_export()
        return website()
    if selected_source in {"filesystem", "files", "legacy"}:
        return run_filesystem_pipeline()
    raise ValueError("TRENDA_SOURCE must be 'database' or 'filesystem'")


def main() -> None:
    run_all()


if __name__ == "__main__":
    main()
