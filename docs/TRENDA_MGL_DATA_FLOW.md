MarsGenLab + TrendA Data Flow

TrendA has two ways to build its run table:

1. Legacy filesystem mode
   - `trenda/directory_search.py` finds run folders.
   - `trenda/metrics_search.py` reads InterOp files and writes `Total_summary.csv`.
   - `trenda/data_tidy.py` formats that CSV into `cleaned_file.csv`.
   - `trenda/website.py` turns `cleaned_file.csv` into static TrendA pages.

2. MarsGenLab database mode
   - `trenda/mgl_database.py` queries Postgres with `MGL_TRENDA_SQL`.
   - The query reads MGL tables such as `mdx.pools`, `mdx.runs`,
     `mdx.samples`, and `mdx.interop_run_summary`.
   - It maps those rows into the same columns TrendA expects and writes
     `cleaned_file.csv`.
   - It also writes `Total_summary.csv` as a compatibility artifact, but the
     database is the source of truth.

The integrated MarsGenLab home page does not read `Total_summary.csv`. It calls
`_load_trenda_rows_for_ui()` in `app/routes/pages.py`, which runs
`MGL_TRENDA_SQL` directly and converts the result with
`build_trenda_dataframe()`. The home table is still one row per pool, so it uses
the latest TrendA row only for the per-pool metric columns. The plotting data
keeps all TrendA rows, including repeated `Pool ID` values for repeat runs.

Duplicate handling:

Repeated pool IDs are valid TrendA data because the same pool can be sequenced
more than once. The tidy step keeps those duplicate `Pool ID` rows and sorts by
date instead of dropping older runs.

Mock load testing:

Use `scripts/seed_mock_pools.py` for local volume testing. By default it models
a realistic high-throughput scenario of 5 pools per week across a 10-year date
window, split across past and future dates. Override `--pools`, `--date-start`,
`--date-years`, or `--pools-per-week` when testing a different scenario.
