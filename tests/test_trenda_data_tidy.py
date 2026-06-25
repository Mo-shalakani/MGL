from __future__ import annotations

from pathlib import Path

import pandas as pd

from trenda.data_tidy import clean_file


def test_clean_file_keeps_duplicate_pool_ids_as_separate_runs(tmp_path: Path) -> None:
    """A repeated Pool ID can mean the same pool was sequenced more than once."""
    input_csv = tmp_path / "Total_summary.csv"
    output_csv = tmp_path / "cleaned_file.csv"
    pd.DataFrame(
        [
            {"Pool ID": "Pool_1001", "Run Name": "run-old", "Date": "2024-01-01"},
            {"Pool ID": "Pool_1001", "Run Name": "run-new", "Date": "2024-02-01"},
            {"Pool ID": "Pool_1002", "Run Name": "run-other", "Date": "2024-03-01"},
        ]
    ).to_csv(input_csv, index=False)

    clean_file(str(input_csv), str(output_csv))

    result = pd.read_csv(output_csv)
    assert list(result["Run Name"]) == ["run-old", "run-new", "run-other"]
    assert list(result["Pool ID"]).count("Pool_1001") == 2
