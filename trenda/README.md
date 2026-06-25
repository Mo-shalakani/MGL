# TrendA

TrendA now lives inside the MarsGenLab checkout instead of a sibling
`../TrendA-1` directory. MarsGenLab serves the generated pages in this folder:

- `page1_runs.html`
- `compare.html`
- `run_plots.html`

## Running

From the MarsGenLab repo root:

```sh
docker compose -f docker-compose.local.yml exec app python -m trenda
```

By default this queries the MarsGenLab database, writes `cleaned_file.csv`, and
regenerates the HTML pages from that CSV. It keeps the original TrendA
LH00575-only behavior. To include every sequencer machine:

```sh
docker compose -f docker-compose.local.yml exec app env TRENDA_MACHINE=all python -m trenda
```

The old filesystem-scanning workflow is still available for comparison:

```sh
docker compose -f docker-compose.local.yml exec app env TRENDA_SOURCE=filesystem python -m trenda
```

## Pipeline Steps

1. `mgl_database.py` exports one row per imported MGL InterOp run into
   `cleaned_file.csv`.
2. `website.py` builds the static HTML pages served by MarsGenLab.

Legacy filesystem mode still uses:

1. `directory_search.py` finds LH00575 run folders and writes
   `filtered_directories.csv`.
2. `metrics_search.py` extracts InterOp metrics and writes `Total_summary.csv`.
3. `data_tidy.py` cleans the extracted metrics and writes `cleaned_file.csv`.
4. `website.py` builds the static HTML pages served by MarsGenLab.

## Runtime Paths

TrendA follows the same container paths as MarsGenLab:

- Database: `DATABASE_URL`, inherited from the MarsGenLab app settings.
- Runs, only in legacy filesystem mode: `TRENDA_RUNS_ROOT`, then `INTEROP_ROOT`,
  then `RUNS_WATCH_ROOT`, falling back to `/data/runs`.
- Samplesheets: `TRENDA_SAMPLESHEETS_ROOT`, then `SAMPLESHEETS_ROOT`, falling
  back to `/data/samplesheets`.
- Output: `TRENDA_OUTPUT_ROOT`, falling back to this `trenda/` directory.
