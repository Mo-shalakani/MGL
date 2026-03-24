from __future__ import annotations

from app.services.sample_classification import (
    is_technical_sample,
    sample_id_looks_technical,
    vpanel_looks_technical,
)


def test_sample_id_looks_technical_uses_26letter_and_keeps_legacy_prefixes() -> None:
    # 26LETTER is the new technical-report token. We keep 25S/25LM compatibility
    # so older imports continue to classify as technical.
    assert sample_id_looks_technical("26LETTER-013M0005") is True
    assert sample_id_looks_technical("25SP-013M0005") is True
    assert sample_id_looks_technical("26LM-013M0005") is True


def test_sample_id_looks_technical_does_not_match_old_26s_token_by_itself() -> None:
    # The new rule intentionally drops the legacy 26S shortcut in favor of the
    # 26LETTER marker.
    assert sample_id_looks_technical("26S-013M0005") is False


def test_vpanel_looks_technical_for_gosh_and_barts_labels() -> None:
    assert vpanel_looks_technical("GOSH somatic cohort") is True
    assert vpanel_looks_technical("barts panel v2") is True
    assert vpanel_looks_technical("Oxford panel") is False


def test_is_technical_sample_uses_vpanel_override_for_import_classification() -> None:
    # The import path passes both the sample ids and the vpanel text, so panel
    # metadata can classify a sample even when the identifier itself is neutral.
    assert is_technical_sample(("NGS-0001", "NGS-0001"), vpanel="BARTS cohort") is True
    assert is_technical_sample(("NGS-0001", "NGS-0001"), vpanel="Clinical cohort") is False
