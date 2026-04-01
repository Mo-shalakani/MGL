from __future__ import annotations

from app.services.sample_classification import (
    is_technical_sample,
    sample_id_looks_technical,
    vpanel_looks_technical,
)


def test_sample_id_looks_technical_uses_26letter_and_keeps_legacy_prefixes() -> None:
    # Keep explicit legacy prefixes for compatibility.
    assert sample_id_looks_technical("26LETTER-013M0005") is True
    assert sample_id_looks_technical("25SP-013M0005") is True
    assert sample_id_looks_technical("26LM-013M0005") is True


def test_sample_id_looks_technical_accepts_26_plus_literal_letter_token() -> None:
    # Operational rule: 26 + literal letter token should classify as technical.
    assert sample_id_looks_technical("26S-013M0005") is True
    assert sample_id_looks_technical("26SP065M0047-26E00004281-T") is True


def test_vpanel_looks_technical_for_gosh_and_barts_labels() -> None:
    assert vpanel_looks_technical("GOSH somatic cohort") is True
    assert vpanel_looks_technical("barts panel v2") is True
    assert vpanel_looks_technical("Oxford panel") is False


def test_is_technical_sample_uses_vpanel_override_for_import_classification() -> None:
    # The import path passes both the sample ids and the vpanel text, so panel
    # metadata can classify a sample even when the identifier itself is neutral.
    assert is_technical_sample(("NGS-0001", "NGS-0001"), vpanel="BARTS cohort") is True
    assert is_technical_sample(("NGS-0001", "NGS-0001"), vpanel="Clinical cohort") is False


def test_is_technical_sample_primary_id_does_not_apply_25s_26s_rules() -> None:
    # Operational rule: 25S/26S checks apply to secondary id only.
    assert (
        is_technical_sample(
            primary_sample_id="25SP353M0028-510282145-T",
            secondary_sample_id="510282145-T",
            vpanel="Clinical cohort",
        )
        is False
    )


def test_is_technical_sample_secondary_id_applies_25s_26s_rules() -> None:
    assert (
        is_technical_sample(
            primary_sample_id="510282145-T",
            secondary_sample_id="25SP353M0028-510282145-T",
            vpanel="Clinical cohort",
        )
        is True
    )
