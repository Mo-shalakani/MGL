from __future__ import annotations

from pathlib import Path

import pandas as pd

from trenda.website import load_rows_from_csv, main


def test_load_rows_from_csv_converts_reads_pf_count_to_percent(tmp_path: Path) -> None:
    input_csv = tmp_path / "cleaned_file.csv"
    pd.DataFrame(
        [
            {
                "Run Name": "20260612_LH00575_0263_A22K7JCLT1",
                "Date": "2026-06-12",
                "Pool ID": "Pool_4022",
                "Machine": "LH00575",
                "Reads": 200,
                "Reads Pf": 150,
            }
        ]
    ).to_csv(input_csv, index=False)

    rows, metrics = load_rows_from_csv(str(input_csv))

    assert "% Read Pf" in metrics
    assert rows[0]["% Read Pf"] == 75.0


def test_main_reads_csv_from_trenda_data_root_and_writes_to_output_root(tmp_path: Path, monkeypatch) -> None:
    data_root = tmp_path / "data"
    output_root = tmp_path / "output"
    data_root.mkdir()
    pd.DataFrame(
        [
            {
                "Run Name": "20260612_LH00575_0263_A22K7JCLT1",
                "Date": "2026-06-12",
                "Pool ID": "Pool_4022",
                "Machine": "LH00575",
                "% >= Q30": 93.5,
            }
        ]
    ).to_csv(data_root / "cleaned_file.csv", index=False)

    monkeypatch.setenv("TRENDA_DATA_ROOT", str(data_root))
    page1_path, compare_path, run_plots_path = main(output_dir=output_root)

    assert page1_path == output_root / "page1_runs.html"
    assert compare_path == output_root / "compare.html"
    assert run_plots_path == output_root / "run_plots.html"
    assert page1_path.exists()
