from __future__ import annotations

from pathlib import Path

import pandas as pd

from trenda.website import load_rows_from_csv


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
