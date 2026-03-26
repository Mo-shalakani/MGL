from __future__ import annotations

from app.services.external_importer import _normalize_germline_galeas_vpanel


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
