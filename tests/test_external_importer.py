from __future__ import annotations

from app.services.external_importer import (
    _normalize_external_import_vpanel,
    _normalize_germline_galeas_vpanel,
    _normalize_rmh200solidhrd_vpanel,
)
from app.services.mcodes_resolver import format_mcodes_lookup_sample_id


def test_normalize_germline_galeas_vpanel_drops_v1_0_on_same_target_bed() -> None:
    target_bed, vpanel = _normalize_germline_galeas_vpanel(
        "GaleasHereditary",
        "GaleasHereditaryv1.0",
    )
    assert target_bed == "GaleasHereditary"
    assert vpanel == "GaleasHereditary"


def test_normalize_germline_galeas_vpanel_keeps_value_when_target_bed_differs() -> None:
    target_bed, vpanel = _normalize_germline_galeas_vpanel(
        "RMH200Solidv3",
        "GaleasHereditaryv1.0",
    )
    assert target_bed == "RMH200Solidv3"
    assert vpanel == "GaleasHereditaryv1.0"


def test_normalize_germline_galeas_vpanel_keeps_non_v1_versions() -> None:
    target_bed, vpanel = _normalize_germline_galeas_vpanel(
        "GaleasHereditary",
        "GaleasHereditaryv2.0",
    )
    assert target_bed == "GaleasHereditary"
    assert vpanel == "GaleasHereditaryv2.0"


def test_normalize_rmh200solidhrd_vpanel_drops_v1_0() -> None:
    assert _normalize_rmh200solidhrd_vpanel("RMH200SolidHRDv1.0") == "RMH200SolidHRD"
    assert _normalize_rmh200solidhrd_vpanel("RMH200SolidHRDv1") == "RMH200SolidHRD"


def test_normalize_rmh200solidhrd_vpanel_keeps_non_v1_versions() -> None:
    assert _normalize_rmh200solidhrd_vpanel("RMH200SolidHRDv2.0") == "RMH200SolidHRDv2.0"


def test_normalize_external_import_vpanel_strips_lung_trailing_version_token() -> None:
    assert _normalize_external_import_vpanel("Lungv3.0Extendedv1.0") == "Lungv3.0Extended"


def test_format_mcodes_lookup_sample_id_splits_first_token_for_export() -> None:
    assert format_mcodes_lookup_sample_id("26SP118M0146-510234845-T") == "26SP-118M0146"
