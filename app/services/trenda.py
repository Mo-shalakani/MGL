from __future__ import annotations

"""
TrendA generated-page resolver.

Teaching note:
- TrendA already owns its report-generation workflow. It writes three static
  HTML files that contain the original JavaScript, styling, and embedded data.
- MarsGenLab should not join arbitrary URL paths into filesystem paths. We
  whitelist the exact generated pages and serve only those behind auth.
"""

import os
from pathlib import Path

from ..config import get_settings


ALLOWED_TRENDA_PAGES = frozenset({"page1_runs.html", "compare.html", "run_plots.html"})

TRENDA_PAGE_TEXT_OVERRIDES = {
    "page1_runs.html": {
        "Selected runs quality metrics": "Plot selected data",
        "All runs quality metrics": "Plot all data",
    },
}


def _repo_root() -> Path:
    """Return the MarsGenLab checkout root based on this module's location."""
    return Path(__file__).resolve().parents[2]


def _default_repo_trenda_root() -> Path:
    """Return the in-repository TrendA folder used by local non-Docker runs."""
    return _repo_root() / "trenda"


def _candidate_roots() -> list[Path]:
    configured = Path(os.getenv("TRENDA_ROOT", get_settings().trenda_root))
    candidates: list[Path] = []

    def add_candidate(path: Path) -> None:
        # Avoid repeated filesystem checks when relative and absolute candidates
        # point to the same in-repo folder.
        if path not in candidates:
            candidates.append(path)

    add_candidate(configured)
    if not configured.is_absolute():
        add_candidate(_repo_root() / configured)

    # Host-side tests and direct uvicorn runs can use the checked-in TrendA
    # folder when no explicit TrendA root is configured.
    if not os.getenv("TRENDA_ROOT"):
        add_candidate(_default_repo_trenda_root())

    return candidates


def resolve_trenda_page_path(page_name: str) -> Path | None:
    """Resolve one generated TrendA HTML page, or return ``None`` if unavailable."""
    if page_name not in ALLOWED_TRENDA_PAGES:
        return None

    for root in _candidate_roots():
        candidate = root / page_name
        if candidate.exists() and candidate.is_file():
            return candidate

    return None


def render_trenda_page_html(page_name: str, page_path: Path) -> str | None:
    """Return customized HTML for pages that need MarsGenLab-side text tweaks.

    Teaching note:
    - TrendA generates these HTML files outside this app.
    - Small presentation overrides are safer here than editing generated output,
      because the wording remains stable after TrendA regenerates its reports.
    """
    replacements = TRENDA_PAGE_TEXT_OVERRIDES.get(page_name)
    if not replacements:
        return None

    html = page_path.read_text(encoding="utf-8")
    for old, new in replacements.items():
        html = html.replace(old, new)
    return html
