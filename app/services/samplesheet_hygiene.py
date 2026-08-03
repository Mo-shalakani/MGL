from __future__ import annotations

from typing import Any


def find_embedded_newline_columns(row: dict[str, Any]) -> list[str]:
    """Return row keys whose values contain embedded CR/LF characters.

    Teaching note:
    - HPC samplesheets are operational flat files, so one sample should map to
      one physical CSV record.
    - We intentionally reject multiline cell content instead of trying to guess
      whether the uploader meant to preserve it.
    """
    bad_keys: list[str] = []
    for key, value in row.items():
        if key in {"__orig_headers", "__line_number"}:
            continue
        if value is None:
            continue
        text = str(value)
        if "\n" in text or "\r" in text:
            bad_keys.append(key)
    return bad_keys


def sanitize_metadata_value(value: Any) -> str:
    """Normalize free-form metadata values before persisting them.

    Teaching note:
    - Metadata is intentionally flexible, but we still remove line-break
      characters so downstream JSON and CSV consumers are not surprised by
      Excel-introduced hidden newlines.
    """
    if value is None:
        return ""
    text = str(value)
    return text.replace("\r", " ").replace("\n", " ").strip()
