"""
data_tidy.py

Cleans extracted sequencing run metrics by:
- Formatting dates.
- Filtering out irrelevant records.

UPDATED:
- Keeps Machine column (if present).
- Keeps ONLY valid Pool IDs (Pool_....).
- Keeps duplicate Pool IDs. The same pool can appear more than once when it has
  multiple sequencing runs, and TrendA should show each run instead of keeping
  only the latest one.
- Leaves Side / Reagent Kit untouched so website can show them.
"""

import pandas as pd


def clean_file(input_file, output_file):
    if not pd.io.common.file_exists(input_file):
        pd.DataFrame().to_csv(output_file, index=False)
        print(f"3️⃣ ⚠️ Input file not found: {input_file}. Wrote empty output: {output_file}")
        return

    df = pd.read_csv(input_file)
    if df.empty:
        df.to_csv(output_file, index=False)
        print(f"3️⃣ ⚠️ Input file has no rows. Wrote empty output: {output_file}")
        return

    duplicate_column = "Pool ID"
    date_column = "Date"

    # Parse Date flexibly (handles YYYY-MM-DD and US timestamp formats)
    if date_column in df.columns:
        df[date_column] = pd.to_datetime(
            df[date_column].astype(str).str.strip(),
            errors="coerce"
        )
    else:
        df[date_column] = pd.NaT

    # Keep ONLY valid Pool IDs
    if duplicate_column in df.columns:
        df = df[df[duplicate_column].astype(str).fillna("").str.startswith("Pool_")].copy()
    else:
        print(f"3️⃣ ⚠️ Column '{duplicate_column}' missing. Rows will be kept without Pool ID filtering.")

    # Sort by date (unknown dates last). We intentionally keep duplicate Pool
    # IDs because repeated pool rows represent repeated sequencing runs.
    if date_column in df.columns:
        df = df.sort_values(by=date_column, ascending=True, na_position="last")

    # Remove column named "0" if it exists
    if "0" in df.columns:
        df.drop(columns=["0"], inplace=True)

    # Output Date as YYYY-MM-DD (string) for CSV
    if date_column in df.columns:
        df[date_column] = df[date_column].dt.date.astype(str).replace("NaT", "").replace("", "No data")

    # Make missing text fields explicit.
    for col in ["Pool ID", "Run Name", "Machine", "Side", "Reagent Kit"]:
        if col in df.columns:
            df[col] = df[col].astype(str).replace({"nan": "", "None": ""}).str.strip()
            df[col] = df[col].replace("", "No data")

    df.to_csv(output_file, index=False)
    print(f"3️⃣ ✅ Cleaned file saved as {output_file}")
