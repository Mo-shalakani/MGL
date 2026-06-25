from __future__ import annotations

from pathlib import Path

from app.services.trenda import render_trenda_page_html, resolve_trenda_page_path


def test_resolve_trenda_page_path_whitelists_generated_pages(tmp_path: Path, monkeypatch) -> None:
    page = tmp_path / "page1_runs.html"
    page.write_text("<html>TrendA</html>", encoding="utf-8")
    monkeypatch.setenv("TRENDA_ROOT", str(tmp_path))

    assert resolve_trenda_page_path("page1_runs.html") == page
    assert resolve_trenda_page_path("../README.md") is None
    assert resolve_trenda_page_path("not-generated.html") is None


def test_resolve_trenda_page_path_returns_none_when_allowed_page_is_missing(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("TRENDA_ROOT", str(tmp_path))

    assert resolve_trenda_page_path("compare.html") is None


def test_resolve_trenda_page_path_uses_checked_in_trenda_by_default(monkeypatch) -> None:
    monkeypatch.delenv("TRENDA_ROOT", raising=False)

    repo_root = Path(__file__).resolve().parents[1]
    expected = repo_root / "trenda" / "page1_runs.html"

    assert resolve_trenda_page_path("page1_runs.html") == expected


def test_render_trenda_page_html_applies_button_label_overrides(tmp_path: Path) -> None:
    page = tmp_path / "page1_runs.html"
    page.write_text(
        "\n".join(
            [
                "<button>Selected runs quality metrics</button>",
                "<button>All runs quality metrics</button>",
            ]
        ),
        encoding="utf-8",
    )

    html = render_trenda_page_html("page1_runs.html", page)

    assert html is not None
    assert "Plot selected data" in html
    assert "Plot all data" in html
    assert "Selected runs quality metrics" not in html
    assert "All runs quality metrics" not in html
