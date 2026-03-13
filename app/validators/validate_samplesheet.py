"""
Samplesheet validation utilities (package-friendly import).

Extracted from validate_samplesheet.py (root) for use within the app.
Only exposes SamplesheetValidator with validate_row() and helpers.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Callable
import re
from ..vpanel_labels import (
    base_from_allowed_panel_label,
    canonical_target_bed_base,
    resolve_vpanel_reference,
    version_lookup_candidates,
)


class SamplesheetValidator:
    """Class to handle samplesheet validation logic.

    Teaching note:
    - Keep validation logic deterministic and side-effect free.
    - validate_row() should not depend on file context.
    """

    def __init__(
        self,
        vpanel_allowed_map: Optional[Dict[str, List[str]]] = None,
        pool_exists_fn: Optional[Callable[[str], bool]] = None,
    ):
        self.allowed_seq = [
            "capture",
            "wes",
            "wgs",
            "lcwgs",
            "rna_seq",
            "cfdna",
            "nanopore",
        ]
        self.allowed_origin = ["tumour", "germline"]
        self.allowed_sex = ["male", "female", "unknown"]
        self.allowed_cohort = ["clinical", "research", "validation"]
        self.allowed_analysis = [
            "analysis_full",
            "vpanel",
            "demultiplex",
            "snv",
            "qc",
            "cnv",
            "sv",
            "report",
        ]
        # Map: vpanel code -> list of allowed panel bases (e.g., ["RMH200Solid","Haemonc"]).
        # If None, special checks against vpanel table are skipped.
        self.vpanel_allowed_map = vpanel_allowed_map or {}
        # Optional callback to check DB existence of a pool code when using generated format
        # Teaching note: keep validator side-effect free; inject dependencies via callables.
        self._pool_exists_fn = pool_exists_fn

    def validate_pool_id(self, pool_id: str) -> bool:
        """Validate pool_id format.

        Accepts either:
        - Legacy: Pool_XXXX (4 digits)
        - Generated: Pool_YYYYNNNN (8 digits: 4-digit year + 4-digit sequence),
          but only if a provided pool_exists_fn confirms the Pool_ID exists in DB.
        """
        if not pool_id:
            return False
        # Accept case-insensitive 'pool_' prefix; enforce canonical 'Pool_' when checking DB
        if not pool_id.lower().startswith("pool_"):
            return False
        suffix = pool_id[5:]
        # Legacy format: exactly 4 digits
        if len(suffix) == 4 and suffix.isdigit():
            return True
        # Generated format: exactly 8 digits (year + 4-digit sequence)
        if len(suffix) == 8 and suffix.isdigit():
            # Require DB existence if callback is provided; otherwise reject to avoid arbitrary values
            if self._pool_exists_fn is not None:
                try:
                    canon = f"Pool_{suffix}"
                    return bool(self._pool_exists_fn(canon))
                except Exception:
                    return False
            return False
        return False

    def validate_numeric(self, value: str) -> bool:
        """Check if value can be converted to float (empty allowed)."""
        if value is None or value == "":
            return True
        try:
            float(value)
            return True
        except Exception:
            return False

    def validate_row(self, row: Dict[str, str]) -> List[str]:
        """Validate a single normalized row and return list of invalid field keys."""
        errors: List[str] = []

        def _has_whitespace(val: str) -> bool:
            return bool(re.search(r"\s", val or ""))

        if not self.validate_pool_id(row.get("pool_id", "")):
            errors.append("pool_id")
        if not (row.get("samp_id", "").strip()):
            errors.append("samp_id")
        # Reject whitespace in sample identifiers/names so downstream tools that
        # parse CSV tokens by delimiters do not receive ambiguous IDs.
        if _has_whitespace((row.get("samp_id") or "").strip()):
            errors.append("samp_id_spaces")
        if _has_whitespace((row.get("samp_name") or "").strip()):
            errors.append("samp_name_spaces")
        if row.get("samp_pair") and row.get("samp_pair") == row.get("samp_id"):
            errors.append("samp_pair")
        # Temporarily skip samp_origin validation (to be reintroduced later)
        if not row.get("index_id", "").strip():
            errors.append("index_id")
        if not row.get("index", "").strip():
            errors.append("index")
        if not row.get("index2", "").strip():
            errors.append("index2")
        # seq_type validation (standard list)
        seq_raw = (row.get("seq_type", "") or "").strip()
        seq_lc = seq_raw.lower()
        if seq_lc not in [x.lower() for x in self.allowed_seq]:
            errors.append("seq_type")
        # Temporarily skip bed_file validation (to be reintroduced later)
        vpanel_val = (row.get("vpanel", "") or "").strip()
        if not vpanel_val:
            errors.append("vpanel")
        else:
            # If DB mapping provided, ensure vpanel exists
            # Exceptions: these vpannels are accepted without DB existence check
            special_vp = vpanel_val.lower() in ("rmh200", "rmh200solid", "haemonc", "wgs")
            def _resolve_key(val: str) -> Optional[str]:
                if val in self.vpanel_allowed_map:
                    return val
                up = val.upper()
                if up in self.vpanel_allowed_map:
                    return up
                # Split optional version suffix (case-insensitive 'v')
                m = re.search(r"(?i)\s*v\s*([0-9]+(?:\.[0-9]+)?)\s*$", val)
                base = re.sub(r"(?i)\s*v\s*[0-9]+(?:\.[0-9]+)?\s*$", "", val).strip()
                ver = m.group(1) if m else None
                candidates: List[str] = []
                if base:
                    if ver:
                        # Strict version match: if uploader supplies a version,
                        # do not fall back to base-only name.
                        for vv in version_lookup_candidates(ver):
                            candidates.extend([
                                f"{base}v{vv}",
                                f"{base}V{vv}",
                                f"{base.upper()}v{vv}",
                                f"{base.upper()}V{vv}",
                            ])
                    else:
                        candidates.extend([base, base.upper()])
                for c in candidates:
                    if c in self.vpanel_allowed_map:
                        return c
                # Alias-aware fallback (e.g., ct_PAED_Diagnostic2 -> ct_PAED_Diagnosticv2.0)
                ref = resolve_vpanel_reference(val)
                if ref:
                    alias_candidates: List[str] = []
                    if ref.version:
                        for vv in version_lookup_candidates(ref.version):
                            alias_candidates.extend(
                                [
                                    f"{ref.name}v{vv}",
                                    f"{ref.name}V{vv}",
                                    f"{ref.name.upper()}v{vv}",
                                    f"{ref.name.upper()}V{vv}",
                                ]
                            )
                    else:
                        alias_candidates.extend([ref.name, ref.name.upper()])
                    for c in alias_candidates:
                        if c in self.vpanel_allowed_map:
                            return c
                return None

            if self.vpanel_allowed_map and (not special_vp) and (_resolve_key(vpanel_val) is None):
                errors.append("vpanel_not_found")

        # target_bed evaluation against vpanel-associated panel bases
        bed_raw = (row.get("target_bed", "") or "").strip()
        bed_lc = bed_raw.lower()
        bed_canon = canonical_target_bed_base(bed_raw)
        if bed_lc == "wgs":
            # WGS is allowed as a free-form special and should not be enforced against allowed_panels
            bed_canon = "WGS"
        if bed_canon:
            # Skip enforcement if vpanel itself is one of the special labels (exception)
            is_special_vp = vpanel_val.lower() in ("rmh200", "rmh200solid", "haemonc", "wgs")
            # If target_bed is WGS, do not enforce allowed_panels regardless of vpanel
            if bed_canon == "WGS":
                pass
            elif not is_special_vp:
                key = _resolve_key(vpanel_val)
                allowed = set(self.vpanel_allowed_map.get(key or "", []))
                # Normalize allowed_panels entries to base names (strip version suffix).
                allowed_bases = {
                    base_from_allowed_panel_label(a) or str(a)
                    for a in allowed
                    if a is not None
                }
                if bed_canon not in allowed_bases:
                    errors.append("target_bed_not_allowed")

        if not self.validate_numeric(row.get("tumour_content", "")):
            errors.append("tumour_content")

        # Temporarily skip sex, cohort, and analysis_type validation (to be reintroduced later)

        return errors
