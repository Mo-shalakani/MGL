"""
Helpers for parsing and normalizing allowed panel labels.

Teaching note:
- We keep these helpers pure and dependency-free so they can be reused
  across API routes, UI routes, and validators without circular imports.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Optional


_LABEL_RE = re.compile(
    r"(?i)^(rmh200solid|rmh200|haemonc)\s*(?:v\s*([0-9]+(?:\.[0-9]+)?))?\s*$"
)


@dataclass(frozen=True)
class AllowedPanelLabel:
    base: str
    version: Optional[str]

    @property
    def canonical(self) -> str:
        return f"{self.base}v{self.version}" if self.version else self.base


def parse_allowed_panel_label(raw: str | None) -> Optional[AllowedPanelLabel]:
    """Parse labels like 'RMH200Solid', 'RMH200Solidv1.3', 'Haemonc v3.0'.

    Returns a normalized base name and optional version.
    """
    if not raw:
        return None
    m = _LABEL_RE.match(raw.strip())
    if not m:
        return None
    base_raw = (m.group(1) or "").lower()
    version = m.group(2)
    if base_raw in ("rmh200solid", "rmh200"):
        base = "RMH200Solid"
    else:
        base = "Haemonc"
    return AllowedPanelLabel(base=base, version=version)


def canonical_allowed_panel_label(raw: str | None) -> Optional[str]:
    """Return canonical label string (e.g., 'RMH200Solidv1.3') or None."""
    parsed = parse_allowed_panel_label(raw)
    return parsed.canonical if parsed else None


def canonical_allowed_panel_label_versioned(raw: str | None) -> Optional[str]:
    """Return canonical label only if a version is provided."""
    parsed = parse_allowed_panel_label(raw)
    if not parsed or not parsed.version:
        return None
    return parsed.canonical


def base_from_allowed_panel_label(raw: str | None) -> Optional[str]:
    """Extract canonical base (e.g., 'RMH200Solid') from a label."""
    parsed = parse_allowed_panel_label(raw)
    return parsed.base if parsed else None


def canonical_target_bed_base(raw: str | None) -> Optional[str]:
    """Map target_bed values to canonical panel bases used by vpanels."""
    if not raw:
        return None
    val = raw.strip()
    m = re.match(
        r"(?i)^(rmh200solid|rmh200|haemonc)\s*(?:v\s*[0-9]+(?:\.[0-9]+)?)?\s*$",
        val,
    )
    if not m:
        return None
    base_raw = (m.group(1) or "").lower()
    if base_raw in ("rmh200solid", "rmh200"):
        return "RMH200Solid"
    if base_raw == "haemonc":
        return "Haemonc"
    return None
