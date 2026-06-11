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
    r"(?i)^(rmh200solid|rmh200|haemonc|galeashereditary)\s*(?:v\s*([0-9]+(?:\.[0-9]+)?))?\s*$"
)
_GENERIC_VPANEL_RE = re.compile(
    r"(?i)^\s*(.+?)\s*v\s*([0-9]+(?:\.[0-9]+)?)\s*$"
)


@dataclass(frozen=True)
class VPanelReference:
    name: str
    version: Optional[str]


_SPECIAL_VPANEL_ALIASES = {
    # Alias token -> canonical name/version + preferred export label.
    "ct_paed_diagnostic2": {
        "name": "ct_PAED_Diagnostic",
        "version": "2.0",
        "export_label": "ct_PAED_Diagnostic2",
        "panel_base": "ct_PAED_Diagnostic",
    },
    "ct_paed_diagnosticv2": {
        "name": "ct_PAED_Diagnostic",
        "version": "2.0",
        "export_label": "ct_PAED_Diagnostic2",
        "panel_base": "ct_PAED_Diagnostic",
    },
    "ct_paed_diagnosticv2.0": {
        "name": "ct_PAED_Diagnostic",
        "version": "2.0",
        "export_label": "ct_PAED_Diagnostic2",
        "panel_base": "ct_PAED_Diagnostic",
    },
    # Operational alias:
    # "Haemoncv3" should resolve to DB panel version 3.1.
    # Keep the export label version-exact so downstream filenames reflect the
    # canonical DB version rather than the shorthand upload token.
    "haemoncv3": {
        "name": "Haemonc",
        "version": "3.1",
        "export_label": "Haemoncv3.1",
        "panel_base": "Haemonc",
    },
}


def _norm_alias_key(raw: str | None) -> str:
    if not raw:
        return ""
    return re.sub(r"\s+", "", raw).lower()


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
    elif base_raw == "galeashereditary":
        base = "GaleasHereditary"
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
    alias = _SPECIAL_VPANEL_ALIASES.get(_norm_alias_key(raw))
    if alias:
        return str(alias.get("panel_base") or alias.get("name") or "").strip() or None
    val = raw.strip()
    m = re.match(
        r"(?i)^(rmh200solid|rmh200|haemonc|galeashereditary)\s*(?:v\s*[0-9]+(?:\.[0-9]+)?)?\s*$",
        val,
    )
    if not m:
        return None
    base_raw = (m.group(1) or "").lower()
    if base_raw in ("rmh200solid", "rmh200"):
        return "RMH200Solid"
    if base_raw == "haemonc":
        return "Haemonc"
    if base_raw == "galeashereditary":
        return "GaleasHereditary"
    return None


def is_unversioned_somatic_bed(raw: str | None) -> bool:
    """Return True when a somatic bed token is missing its version suffix.

    Teaching note:
    - This helper is intentionally narrower than `canonical_target_bed_base()`.
    - We use it only for validation so versioned lookups remain unchanged.
    """
    if not raw:
        return False
    return (raw.strip().lower() in {"rmh200solid", "haemonc"})


def is_somatic_wgs_override_row(
    seq_type: str | None,
    target_bed: str | None,
    vpanel: str | None,
) -> bool:
    """Return True for the lcWGS/WGS somatic override row shape.

    Teaching note:
    - This is intentionally strict: all three text fields must match the override.
    - That keeps the exception isolated to the special somatic samplesheet rows.
    """
    seq = (seq_type or "").strip().lower()
    bed = (target_bed or "").strip().upper()
    vp = (vpanel or "").strip().upper()
    return seq == "lcwgs" and bed == "WGS" and vp == "WGS"


def resolve_vpanel_reference(raw: str | None) -> Optional[VPanelReference]:
    """Resolve a free-text vpanel reference into canonical name/version."""
    if not raw:
        return None
    txt = raw.strip()
    if not txt:
        return None
    alias = _SPECIAL_VPANEL_ALIASES.get(_norm_alias_key(txt))
    if alias:
        return VPanelReference(
            name=str(alias["name"]),
            version=str(alias["version"]),
        )
    m = _GENERIC_VPANEL_RE.match(txt)
    if m:
        return VPanelReference(name=m.group(1).strip(), version=m.group(2).strip())
    return VPanelReference(name=txt, version=None)


def version_lookup_candidates(version: str | None) -> list[str]:
    """Return equivalent version tokens for tolerant DB lookups.

    Teaching note:
    - Operational data may represent the same version as "3" or "3.0".
    - We keep the original token first, then add normalized alternates.
    """
    if version is None:
        return []
    v = str(version).strip()
    if not v:
        return []
    out: list[str] = [v]
    if re.fullmatch(r"[0-9]+", v):
        out.append(f"{v}.0")
    elif re.fullmatch(r"[0-9]+(?:\\.0+)", v):
        out.append(v.split(".", 1)[0])
    dedup: list[str] = []
    for item in out:
        if item not in dedup:
            dedup.append(item)
    return dedup


def preferred_vpanel_export_label(name: str | None, version: str | None, fallback: str) -> str:
    """Return preferred display/export token for known panel aliases."""
    n = (name or "").strip()
    v = (version or "").strip()
    for alias in _SPECIAL_VPANEL_ALIASES.values():
        if str(alias.get("name") or "") == n and str(alias.get("version") or "") == v:
            lbl = str(alias.get("export_label") or "").strip()
            if lbl:
                return lbl
    return fallback
