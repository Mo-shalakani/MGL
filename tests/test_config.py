from __future__ import annotations

from app.config import normalize_db_url, normalize_root_path


def test_normalize_db_url_adds_psycopg_driver_when_missing() -> None:
    raw = "postgresql://user:pass@localhost:5432/mdx"
    out = normalize_db_url(raw)
    assert out == "postgresql+psycopg://user:pass@localhost:5432/mdx"


def test_normalize_db_url_keeps_existing_driver() -> None:
    raw = "postgresql+psycopg://user:pass@localhost:5432/mdx"
    out = normalize_db_url(raw)
    assert out == raw


def test_normalize_root_path_blank_and_slash_become_empty() -> None:
    assert normalize_root_path("") == ""
    assert normalize_root_path("   ") == ""
    assert normalize_root_path("/") == ""


def test_normalize_root_path_adds_leading_slash_and_trims_trailing() -> None:
    assert normalize_root_path("MGL") == "/MGL"
    assert normalize_root_path("/MGL/") == "/MGL"
    assert normalize_root_path("  MGL/subpath/ ") == "/MGL/subpath"
