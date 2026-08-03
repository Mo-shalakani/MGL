from __future__ import annotations

from app.services.samplesheet_hygiene import (
    find_embedded_newline_columns,
    sanitize_metadata_value,
)


def test_find_embedded_newline_columns_ignores_system_keys() -> None:
    row = {
        "samp_id": "S1",
        "gender": "Male",
        "notes": "bad\nvalue",
        "__orig_headers": {"notes": "Notes"},
        "__line_number": 2,
    }

    assert find_embedded_newline_columns(row) == ["notes"]


def test_find_embedded_newline_columns_detects_carriage_return() -> None:
    row = {
        "reservation": "Yes\r",
        "collaborator": "No",
    }

    assert find_embedded_newline_columns(row) == ["reservation"]


def test_sanitize_metadata_value_strips_line_breaks_and_edges() -> None:
    assert sanitize_metadata_value("  first\r\nsecond \n") == "first  second"


def test_sanitize_metadata_value_handles_none() -> None:
    assert sanitize_metadata_value(None) == ""
