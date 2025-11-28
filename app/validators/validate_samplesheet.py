"""
Samplesheet validation utilities (package-friendly import).

Extracted from validate_samplesheet.py (root) for use within the app.
Only exposes SamplesheetValidator with validate_row() and helpers.
"""
from __future__ import annotations

from typing import Any, Dict, List


class SamplesheetValidator:
    """Class to handle samplesheet validation logic.

    Teaching note:
    - Keep validation logic deterministic and side-effect free.
    - validate_row() should not depend on file context.
    """

    def __init__(self):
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

    def validate_pool_id(self, pool_id: str) -> bool:
        """Validate pool_id format: Pool_XXXX where XXXX are 4 digits."""
        if not pool_id:
            return False
        if not pool_id.startswith("Pool_"):
            return False
        suffix = pool_id[5:]
        if len(suffix) != 4:
            return False
        if not suffix.isdigit():
            return False
        return True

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

        if not self.validate_pool_id(row.get("pool_id", "")):
            errors.append("pool_id")
        if not (row.get("samp_id", "").strip()):
            errors.append("samp_id")
        if row.get("samp_pair") and row.get("samp_pair") == row.get("samp_id"):
            errors.append("samp_pair")
        # Temporarily skip samp_origin validation (to be reintroduced later)
        if not row.get("index_id", "").strip():
            errors.append("index_id")
        if not row.get("index", "").strip():
            errors.append("index")
        if not row.get("index2", "").strip():
            errors.append("index2")
        if (row.get("seq_type", "").lower() or "") not in [x.lower() for x in self.allowed_seq]:
            errors.append("seq_type")
        # Temporarily skip bed_file validation (to be reintroduced later)
        if not row.get("vpanel", "").strip():
            errors.append("vpanel")

        if not self.validate_numeric(row.get("tumour_content", "")):
            errors.append("tumour_content")

        # Temporarily skip sex, cohort, and analysis_type validation (to be reintroduced later)

        return errors
