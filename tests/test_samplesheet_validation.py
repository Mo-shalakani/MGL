from __future__ import annotations

from app.validators.validate_samplesheet import SamplesheetValidator


def _base_row(*, target_bed: str) -> dict[str, str]:
    return {
        "pool_id": "Pool_1234",
        "samp_id": "S1",
        "samp_name": "S1",
        "index_id": "IDX1",
        "index": "AAAA",
        "index2": "TTTT",
        "seq_type": "capture",
        "vpanel": "Assayv1.0",
        "target_bed": target_bed,
        "tumour_content": "10",
    }


def test_validate_row_rejects_exact_rmh200solid_and_haemonc_target_beds() -> None:
    validator = SamplesheetValidator(
        {
            "Assayv1.0": ["RMH200Solid", "Haemonc"],
            "AssayV1.0": ["RMH200Solid", "Haemonc"],
        }
    )

    assert "target_bed_version_required" in validator.validate_row(_base_row(target_bed="RMH200Solid"))
    assert "target_bed_version_required" in validator.validate_row(_base_row(target_bed="Haemonc"))


def test_validate_row_allows_versioned_rmh200solid_and_haemonc_target_beds() -> None:
    validator = SamplesheetValidator(
        {
            "Assayv1.0": ["RMH200Solid", "Haemonc"],
            "AssayV1.0": ["RMH200Solid", "Haemonc"],
        }
    )

    assert "target_bed_version_required" not in validator.validate_row(_base_row(target_bed="RMH200Solidv3"))
    assert "target_bed_version_required" not in validator.validate_row(_base_row(target_bed="Haemoncv3.1"))
