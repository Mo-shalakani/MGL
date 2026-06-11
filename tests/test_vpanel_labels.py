from __future__ import annotations

from app.vpanel_labels import (
    VPanelReference,
    base_from_allowed_panel_label,
    canonical_allowed_panel_label,
    canonical_allowed_panel_label_versioned,
    canonical_target_bed_base,
    is_unversioned_somatic_bed,
    is_somatic_wgs_override_row,
    parse_allowed_panel_label,
    preferred_vpanel_export_label,
    resolve_vpanel_reference,
)


def test_parse_allowed_panel_label_with_version() -> None:
    parsed = parse_allowed_panel_label("Haemonc v3.1")
    assert parsed is not None
    assert parsed.base == "Haemonc"
    assert parsed.version == "3.1"


def test_parse_allowed_panel_label_alias_rmh200_maps_to_rmh200solid() -> None:
    parsed = parse_allowed_panel_label("rmh200")
    assert parsed is not None
    assert parsed.base == "RMH200Solid"
    assert parsed.version is None


def test_parse_allowed_panel_label_supports_galeas() -> None:
    parsed = parse_allowed_panel_label("GaleasHereditary v1.0")
    assert parsed is not None
    assert parsed.base == "GaleasHereditary"
    assert parsed.version == "1.0"


def test_parse_allowed_panel_label_invalid_returns_none() -> None:
    assert parse_allowed_panel_label("NotARealPanel") is None


def test_canonical_allowed_panel_label_behaviour() -> None:
    assert canonical_allowed_panel_label("RMH200Solid v1.3") == "RMH200Solidv1.3"
    assert canonical_allowed_panel_label("haemonc") == "Haemonc"
    assert canonical_allowed_panel_label("GaleasHereditary v1.0") == "GaleasHereditaryv1.0"
    assert canonical_allowed_panel_label("unknown") is None


def test_canonical_allowed_panel_label_versioned_requires_version() -> None:
    assert canonical_allowed_panel_label_versioned("RMH200Solid v2.0") == "RMH200Solidv2.0"
    assert canonical_allowed_panel_label_versioned("GaleasHereditary v1.0") == "GaleasHereditaryv1.0"
    assert canonical_allowed_panel_label_versioned("RMH200Solid") is None


def test_base_from_allowed_panel_label() -> None:
    assert base_from_allowed_panel_label("haemonc v3.0") == "Haemonc"
    assert base_from_allowed_panel_label("GaleasHereditary v1.0") == "GaleasHereditary"
    assert base_from_allowed_panel_label("bad label") is None


def test_canonical_target_bed_base_supports_alias_and_standard_values() -> None:
    assert canonical_target_bed_base("ct_paed_diagnostic v2.0") == "ct_PAED_Diagnostic"
    assert canonical_target_bed_base("RMH200Solid v1.3") == "RMH200Solid"
    assert canonical_target_bed_base("Haemonc") == "Haemonc"
    assert canonical_target_bed_base("GaleasHereditary") == "GaleasHereditary"
    assert canonical_target_bed_base("random bed") is None


def test_is_unversioned_somatic_bed_requires_version_suffix() -> None:
    assert is_unversioned_somatic_bed("RMH200Solid") is True
    assert is_unversioned_somatic_bed("Haemonc") is True
    assert is_unversioned_somatic_bed("RMH200Solidv3") is False
    assert is_unversioned_somatic_bed("Haemoncv3.1") is False
    assert is_unversioned_somatic_bed("WGS") is False


def test_is_somatic_wgs_override_row_is_strict() -> None:
    assert is_somatic_wgs_override_row("lcwgs", "WGS", "WGS") is True
    assert is_somatic_wgs_override_row("lcWGS", "wgs", "wgs") is True
    assert is_somatic_wgs_override_row("capture", "WGS", "WGS") is False
    assert is_somatic_wgs_override_row("lcwgs", "RMH200Solidv3", "WGS") is False
    assert is_somatic_wgs_override_row("lcwgs", "WGS", "RMH200Solidv3") is False


def test_resolve_vpanel_reference_alias_generic_and_unversioned() -> None:
    assert resolve_vpanel_reference("ct_paed_diagnostic2") == VPanelReference(
        name="ct_PAED_Diagnostic",
        version="2.0",
    )
    assert resolve_vpanel_reference("My Panel v1.0") == VPanelReference(
        name="My Panel",
        version="1.0",
    )
    assert resolve_vpanel_reference("NoVersionPanel") == VPanelReference(
        name="NoVersionPanel",
        version=None,
    )
    assert resolve_vpanel_reference("") is None


def test_preferred_vpanel_export_label_uses_alias_label_when_known() -> None:
    assert (
        preferred_vpanel_export_label(
            name="ct_PAED_Diagnostic",
            version="2.0",
            fallback="fallback-token",
        )
        == "ct_PAED_Diagnostic2"
    )
    assert preferred_vpanel_export_label("Other", "1.0", "fallback-token") == "fallback-token"


def test_preferred_vpanel_export_label_keeps_full_haemonc_version() -> None:
    assert (
        preferred_vpanel_export_label(
            name="Haemonc",
            version="3.1",
            fallback="Haemoncv3.1",
        )
        == "Haemoncv3.1"
    )
