MarsGenLab — Docker Quick Guide

Overview
- Purpose: Web UI + API for bioinformatics sample management and QC.
- Stack: FastAPI, PostgreSQL, SQLAlchemy 2.x, Jinja2. Packaged with Docker Compose.

Start the app
- Dev (Uvicorn):
  - `docker compose up -d --build`
  - App: http://localhost:8787/login
- Prod (Gunicorn):
  - `cp docker/app.env.example docker/app.env` and set a strong `SECRET_KEY` (e.g., `openssl rand -hex 32`).
  - Use a single compose file (do not combine dev and prod):
    - `docker compose -f docker-compose.prod.yml build app && docker compose -f docker-compose.prod.yml up -d`
  - App: http://localhost:8787/login

Seed or reset the database
- Create schema and admin user:
  - Dev: `docker compose exec app python -m scripts.init_db`
  - Prod: `docker compose -f docker-compose.prod.yml exec app python -m scripts.init_db`
- Drop and recreate `mdx` schema (destructive, safe in dev):
  - Add `--reset` to the above command.
- Seed from a samplesheet CSV (optional):
  - Place your CSVs under `./Samplesheets` (mounted to `/data/samplesheets` in the container).
  - Dev: `docker compose exec app python -m scripts.init_db --reset --seed-samplesheet /data/samplesheets/Pool_3846.hpc.csv`
  - Prod: `docker compose -f docker-compose.prod.yml exec app python -m scripts.init_db --reset --seed-samplesheet /data/samplesheets/Pool_3846.hpc.csv`
- Defaults: admin `admin@example.com` / `admin123` unless overridden via env.

Environment variables
- Dev compose (`env_file`):
  - `docker/app.env.dev` is used by `docker-compose.yml`.
  - Edit it if you need to change defaults for local containers.
- Prod compose (`env_file`):
  - `docker/app.env` is used by `docker-compose.prod.yml`.
  - Copy from `docker/app.env.example` and edit. At minimum set `SECRET_KEY` to a strong secret and review the other values.
  - Tip: keep real secrets out of git; use a non-committed file or secret store.

Security envs
- SECRET_KEY: used by Starlette `SessionMiddleware` to sign/encrypt the browser session cookie.
  - Changing it invalidates all current sessions (users will need to log in again).
  - Not used by CLI scripts or API imports; only the web session layer depends on it.
  - For multiple app replicas, all must share the same value.
- API_KEY: shared secret for server-side API imports.
  - Required header: `X-API-Key: <API_KEY>` on endpoints like `/api/import/samplesheet`, `/api/import/pool`, and `/api/mqc/ingest`.
  - Used by CLI import scripts (`scripts/import_samplesheet.py`, `scripts/import_multiqc.py`, `scripts/import_qc_coverage.py`).
  - Rotate as needed; does not affect login sessions.

API workflow
- Prereqs:
  - Start the stack (dev or prod) and ensure the app is reachable on `http://localhost:8787`.
  - Place files on the host so they are visible in the container mounts:
    - Samplesheets → `./Samplesheets` (inside container: `/data/samplesheets`)
    - MultiQC JSON → `./MultiQC_data/<POOL>/multiqc_data.json`
    - Coverage CSVs → `./qc-coverage-data/<POOL>/*.csv`
  - Know your API key (`API_KEY` env; defaults to `dev-api-key` in dev compose).
- Recommended shell envs for brevity:
  - `export API_URL=http://localhost:8787`
  - `export API_KEY=dev-api-key`  (or the value from `docker/app.env`)
- End-to-end (single-call) flow (preferred):
  - `curl -X POST "$API_URL/api/import/full" \
      -H "X-API-Key: $API_KEY" -H "Content-Type: application/json" \
      -d '{
            "pool_code":"Pool_3846",
            "samplesheet_file":"Pool_3846.hpc.csv",
            "run_folder":"20251114_LH00575_0126_A22FYHKLT1",
            "import_interop_total":false,
            "import_multiqc":true,
            "import_coverage":true
          }'`
  - Order executed: samplesheet → InterOp lanes → (optional) InterOp total → MultiQC + coverage
  - Verify in UI: Pools page shows pool/run; sample counts update as imports complete.

- Step-by-step APIs (if you want separate calls):
  - Samplesheet → creates pool, runs, samples:
    - `curl -X POST "$API_URL/api/import/samplesheet" -H "X-API-Key: $API_KEY" -H "Content-Type: application/json" -d '{"file":"Pool_3846.hpc.csv","pool_code":"Pool_3846"}'`
  - InterOp per-lane aggregates → attaches to the run and pool:
    - `curl -X POST "$API_URL/api/import/interop-lanes" -H "X-API-Key: $API_KEY" -H "Content-Type: application/json" -d '{"run_folder":"20251114_LH00575_0126_A22FYHKLT1","pool_code":"Pool_3846"}'`
  - InterOp total summary (optional):
    - `curl -X POST "$API_URL/api/import/interop" -H "X-API-Key: $API_KEY" -H "Content-Type: application/json" -d '{"run_folder":"20251114_LH00575_0126_A22FYHKLT1","pool_code":"Pool_3846"}'`
  - MultiQC + coverage:
    - `curl -X POST "$API_URL/api/import/pool" -H "X-API-Key: $API_KEY" -H "Content-Type: application/json" -d '{"pool_code":"Pool_3846","import_multiqc":true,"import_coverage":true}'`

Run imports
- InterOp from CSV (lane + total):
  - Generate with Python on host (example):
    - `from interop import read, summary; rm=read('/path/to/run'); import pandas as pd; pd.DataFrame(summary(rm, level='lane')).to_csv('runfolder.csv', index=False); pd.DataFrame(summary(rm, level='total')).to_csv('runfolder_total_summary.csv', index=False)`
  - Dev CLI: `docker compose exec app python -m scripts.import_interop_csv --run-folder 20251114_LH00575_0126_A22FYHKLT1 --lane-file /app/runfolder.csv --total-file /app/runfolder_total_summary.csv`
  - Prod CLI: `docker compose -f docker-compose.prod.yml exec app python -m scripts.import_interop_csv --run-folder 20251114_LH00575_0126_A22FYHKLT1 --lane-file /app/runfolder.csv --total-file /app/runfolder_total_summary.csv`
  - Notes: unique key is `run_folder`; one row in `mdx.interop_run_summary`, N lane rows in `mdx.interop_lane_metrics`.
- InterOp (Illumina run folder metrics):
  - CLI (dev): `docker compose exec app python -m scripts.import_interop --root /data/runs --run 20251114_LH00575_0126_A22FYHKLT1 --pool-code Pool_3846`
  - CLI (prod): `docker compose -f docker-compose.prod.yml exec app python -m scripts.import_interop --root /data/runs --run 20251114_LH00575_0126_A22FYHKLT1`
  - API: `curl -X POST "$API_URL/api/import/interop" -H "X-API-Key: $API_KEY" -H "Content-Type: application/json" -d '{"run_folder":"20251114_LH00575_0126_A22FYHKLT1","pool_code":"Pool_3846"}'`
  - Lane overall aggregates (mean/max per spec):
    - CLI (dev): `docker compose exec app python -m scripts.import_interop_lane_overall --root /data/runs --run 20251114_LH00575_0126_A22FYHKLT1 --pool-code Pool_3846`
    - API: `curl -X POST "$API_URL/api/import/interop-lanes" -H "X-API-Key: $API_KEY" -H "Content-Type: application/json" -d '{"run_folder":"20251114_LH00575_0126_A22FYHKLT1","pool_code":"Pool_3846"}'`
    - Aggregations per lane: mean of Cluster Count, Density, Error Rate, % >= Q30, % Aligned, % Pf; max of Projected Yield G, Reads, Reads Pf. Density/% Pf stored under extras.
- Via API (requires header `X-API-Key: <API_KEY>`):
  - Import samplesheet CSV from server path:
    - `curl -X POST "$API_URL/api/import/samplesheet" -H "X-API-Key: $API_KEY" -H "Content-Type: application/json" -d '{"file":"Pool_3846.hpc.csv","pool_code":"Pool_3846"}'`
    - Path resolution: absolute path or relative to `SAMPLESHEETS_ROOT` (default `/data/samplesheets`).
  - Import MultiQC JSON and coverage CSVs for a pool (from mounted roots):
    - `curl -X POST "$API_URL/api/import/pool" -H "X-API-Key: $API_KEY" -H "Content-Type: application/json" -d '{"pool_code":"Pool_3846","import_multiqc":true,"import_coverage":true}'`
- Samplesheet (create pool/run/samples from CSV):
  - Place CSVs under `./Samplesheets` (mounted to `/data/samplesheets`).
  - Dev (explicit pool): `docker compose exec app python -m scripts.import_samplesheet --file /data/samplesheets/Pool_3846.hpc.csv --pool Pool_3846`
  - Dev (derive pool from CSV): `docker compose exec app python -m scripts.import_samplesheet --file /data/samplesheets/Pool_3846.hpc.csv`
  - Prod (explicit pool): `docker compose -f docker-compose.prod.yml exec app python -m scripts.import_samplesheet --file /data/samplesheets/Pool_3846.hpc.csv --pool Pool_3846`
  - CSV headers expected at minimum: `run_id`, `samp_id`, `samp_name`; optional: `pool_id`/`proj_id`, `vpanel`, `tumour_type`, `tumour_content`.
- MultiQC (general stats):
  - Dev (single pool): `docker compose exec app python -m scripts.import_multiqc --pool Pool_3846`
  - Dev (all pools): `docker compose exec app python -m scripts.import_multiqc`
  - Prod (single pool): `docker compose -f docker-compose.prod.yml exec app python -m scripts.import_multiqc --pool Pool_3846`
- QC coverage metrics (CSV):
  - Dev (single pool): `docker compose exec app python -m scripts.import_qc_coverage --pool Pool_3846`
  - Dev (all pools): `docker compose exec app python -m scripts.import_qc_coverage`
  - Prod (single pool): `docker compose -f docker-compose.prod.yml exec app python -m scripts.import_qc_coverage --pool Pool_3846`

Audit logs (reference)

The app writes a concise audit trail for key actions. Actions commonly used:

- pool
  - `generate_pool`: pool created via UI Generate.
  - `upload_samplesheet`: samplesheet uploaded/imported (filename, rows, runs, etc.).
  - `genelist_export`: vPanel genelist files written for pool samples.
  - `pipeline_submit`: pool moved to pipeline; wrapper submission output recorded.
  - `status_update`: pool status updated via API.
  - `reset_pool`: pool reset (runs/samples deleted; back to sequencing).
  - `process_skip_non_somatic`: Process Pool attempted on non‑Somatic; skipped.
  - `multiqc_submit`: MultiQC job submitted by watcher.
  - `format_reports`: tech report script summary (per-sample results) — written by the report generator.
  - `tech_reports_start` / `tech_reports_stdout`: wrapper around report script (stdout/stderr slices).
  - `pool_qc_import`: import for qc data and multiqc data to DB
- run
  - `interop_import`: InterOp import completed (also mirrored at pool level).
- sample
  - `set_origin`: origin toggled between Technical/Clinical.
  - `update_thresholds`: sample thresholds edited inline.
  - `watcher_sample_complete`: sample watcher marked sample complete (absent from queue).
- panel
  - `create_vpanel`: vpanel created via UI.
  - `create_vpanel_api`: vpanel created via API.

Each audit row stores `entity_type`, `entity_id`, `action`, and a JSON `details` payload with context.

Volumes and paths
- PostgreSQL data: `./docker/db/data` → `/var/lib/postgresql/data` (cluster at `/var/lib/postgresql/data/pgdata`)
- MultiQC data: `./MultiQC_data` → `/data/MultiQC_data`
- Coverage CSVs: `./qc-coverage-data` → `/data/qc-coverage-data`
- Samplesheets: `./Samplesheets` → `/data/samplesheets`
- InterOp run folders: `./runs` → `/data/runs`
 - Analysis output: `./3.analysis` → `/data/3.analysis`

Epic samplesheets (UI)
- Supports uploading a new “Epic” format with headers like `Samp_ID,S_MRN,S_tag,run_ID,...`.
- The app:
  - Detects Epic by header set (case/space-insensitive).
  - Saves original as `.epic.csv` under `/data/samplesheets` (keeps blanks for traceability).
  - Converts to the legacy `.hpc.csv` (written as `<Pool_ID>.hpc.csv`) and imports that.
  - Validates required Epic fields per row: `Samp_ID,S_MRN,S_tag` and `G_SPID,G_MRN,G_tag`; UI shows line errors.
  - Tumour type mapping: looks up `mdx.epic_specimen_source` by `specimen_source_id` and, if found, sets legacy `tumour_type` to `pcgrcode` and adds `specimensourcedescription`.
  - If `tumour_type` is blank in Epic, defaults to `0|any` in the `.hpc.csv`.
  - Pools must match the run’s `ExperimentName` in `<INTEROP_ROOT>/<run_id>/RunParameters.xml`; the UI shows mismatches.

Generate Pool IDs (UI)
- “Generate Pool” button creates a new pool with `pool_code` in the format `Pool_YYYYNNNN` (year + next run id, 4 digits).
- Keeps the pool record minimal; name defaults to `pool_code`.
- Uploading a samplesheet into a pre-generated pool is allowed as long as `run_folder_id` is still blank.

Samplesheet imports
- Legacy `.hpc.csv` continues to work.
- For both UI and API imports:
  - If a pool exists with `run_folder_id` set, re-import is blocked as a duplicate.
  - On run upsert, the app ensures `runs.pool_id` points at the pool (even if the run name existed already).
  - `samples.min_freq` is set from the CSV if present, otherwise from the selected vpanel’s `vaf`.
  - Any extra columns not mapped to typed fields are captured in `samples.metadata` (lowercased keys with provenance).

Pipeline submission & prep
- When a pool moves from `sequencing` → `pipeline` via API:
  - The app creates genelist files for all samples under `/data/3.analysis/<Pool_ID>/vPanels/<SAMPLE>.vpanel.genelist`.
  - It submits a remote job via SSH using `REMOTE_SCRIPT_PATH` (configure in env) with args `<Pool_ID> <Pipeline_Type>`.
  - Provide a wrapper on the compute host that reads `/data/samplesheets/<Pool_ID>.hpc.csv` and builds the pipeline command.
- Included helper: `run_pipeline_wrapper.py` (in project root)
  - CLI: `python run_pipeline_wrapper.py Pool_XXXX Somatic [--run] [--submit-with-sbatch]`.
  - Defaults to `--norun` for safety; uses `--analyses_cmd` and `--samples` flags of your pipeline manager.

Force reset a pool (API)
- Wipes samples and runs for a pool while preserving the `Pool_ID` row and resetting fields:
  - `POST /api/pools/{pool_code}/reset` with header `X-API-Key`.
  - Sets `status='sequencing'`, clears `pipeline` and `run_folder_id`, ensures `name=pool_code` if blank.
  - Useful to clean up test data regardless of current status.

Useful commands
- View app logs: `docker compose logs -f app`
- Stop services: `docker compose down`
- Remove services and data (destructive): `docker compose down -v` and remove `./docker/db/data/pgdata`
- Health endpoint: http://localhost:8787/healthz

Postgres access (psql)
- Interactive shell (prod compose):
  - `docker compose -f docker-compose.prod.yml exec db psql -U mdx -d mdx`
- One-off SQL (prod compose):
  - `docker compose -f docker-compose.prod.yml exec db psql -U mdx -d mdx -c "SELECT NOW();"`
- Interactive shell (dev compose):
  - `docker compose exec db psql -U mdx -d mdx`
- From host (requires local psql):
  - `psql -h localhost -p 5432 -U mdx -d mdx`
- Handy psql commands once inside:
  - List schemas: `\dn`
  - List tables: `\dt`
  - Describe table: `\d mdx.samples`
  - Quit: `\q`

Panels CLI (API-backed)
- Manage assay panels (versioned) and BEDs via API (no UI):
  - List panels:
    - `docker compose exec app python -m scripts.panels_cli list`
  - Add a panel (explicit version):
    - `docker compose exec app python -m scripts.panels_cli add --ngs-panel SOLID_CORE --bed targets/solid_core_v1.bed --version 1.0`
  - Add a panel (auto-increment version for the same `ngs_panel`):
    - `docker compose exec app python -m scripts.panels_cli add --ngs-panel SOLID_CORE --bed targets/solid_core_v2.bed`
- Environment variables used by the CLI:
  - `API_URL` (default `http://127.0.0.1:8787`)
  - `API_KEY` (must match the app's `API_KEY`)
- BED path resolution:
  - If the `--bed` path is relative, it is resolved against `RESOURCES_LOCATION` (default `/app/7.resources` inside the container).
  - Ensure your BEDs exist under `./7.resources` (mounted read-only into the container).

Notes
- The database schema is created by `scripts/init_db.py` (no Alembic yet).
- `--reset` does not auto-seed `Pool_3846.hpc.csv` unless you pass `--seed-samplesheet` or set `SAMPLESHEET`.
- For production hardening: tune Gunicorn workers/timeouts, move secrets to a secure store, and enable backups for the database volume.
- Pools now include a denormalized `run_folder_id` column to show/track the canonical run folder ID for that pool. Imports update this field when a run is associated to the pool.

External report formatter (per-sample)
- Goal: after a pool reaches `Completed` and you click Process on the pool page, run your external formatter for each sample:
  - Command invoked inside the container: `python3 /ext/report_generator/bin/format_reports.py -p <POOL> -s <SAMPLE>`
- Configure and mount:
  - Ensure the host path to your script (e.g., `/mnt/sulley/other/4.testing/ljohnson04/Report_generator`) is accessible to the Docker host.
  - Dev compose: we mount it by default to `/ext/report_generator` (read-only). Adjust the host path in `docker-compose.yml` if needed.
  - Prod compose: same mount in `docker-compose.prod.yml`.
  - Env in `docker/app.env.dev` or `docker/app.env`:
    - `REPORT_GENERATOR_ENABLED=true`
    - `REPORT_GENERATOR_ROOT=/ext/report_generator`
    - `REPORT_GENERATOR_TIMEOUT_SECONDS=300`
    - `REPORT_FORMATTER_ROOT=/data` (script uses this; effective output dir is `<REPORT_FORMATTER_ROOT>/001.reports`)
  - Compose mounts only the reports directory `./001.reports` to `/data/001.reports` for cleaner, immutable deployments.
- Execution details:
  - Trigger: POST `/pools/{pool_id}/process` (button on Pool page), requires pool status `Completed` + CSRF.
  - The app schedules a background task so the UI returns immediately.
  - For each sample in the pool marked `external = true`, it calls the script with `-p <POOL_CODE>` and `-s <SAMPLE_ID>`.
  - It also passes `--gene-method <BED>` based on `samples.target_bed` (canonicalized to `RMH200Solid`, `Haemonc`, or `WGS` when applicable). If `target_bed` is blank, the flag is omitted.
  - Sample ID selection: prefers `molecular_sample_id`, then `ngs_sample_name`, then internal numeric ID.
  - Results are summarized into an `audit_logs` entry with action `format_reports` under the pool entity.
  - Check results via DB query or add a simple admin view if needed.


Run completion watcher
- The app polls a runs directory for `<RUN_ID>/RTAComplete.txt` every 5 minutes.
- When found for a pool in `sequencing`, it imports InterOp metrics and advances status to `pipeline`.
- Configure via env vars:
  - `RUNS_WATCH_ENABLED` (default `true`)
  - `RUNS_WATCH_ROOT` (default `runs`)
  - `RUNS_WATCH_INTERVAL_SECONDS` (default `300`)
  - `INTEROP_ROOT` (default `runs`) — path used by import code; typically same as `RUNS_WATCH_ROOT`.

Teaching note
- The watcher is simple and idempotent; it reuses the `/api/import/interop` logic which upserts metrics.

Pipeline completion watcher
- Polls a remote Slurm head node over SSH every 60s (configurable) to determine when to advance pools from `pipeline` to `completed`.
- Current placeholder behavior: checks `sq | grep -i hello`; if no matches, advances all pools in `pipeline` to `completed`.
- Configure via env vars:
  - `PIPELINE_WATCH_ENABLED` (default `true`)
  - `PIPELINE_WATCH_INTERVAL_SECONDS` (default `60`)
  - `REMOTE_SUBMIT_ENABLED`, `REMOTE_SSH_HOST`, `REMOTE_SSH_USER`, `REMOTE_SSH_PASSWORD` (for SSH connection)
- Future: adjust the matching pattern to use the pool code (e.g., `Pool_XXXX`) for per-pool checks.

Variant Panels (vpanels)
- Purpose: store named gene sets with a VAF threshold and active flag for downstream logic.
- Data model:
  - `mdx.vpanels(id, code, name, vaf, active, genes, allowed_panels, created_at, updated_at)` – VAF is 0..1; `genes` is a non-empty text[]; `allowed_panels` is a subset of `{"RMH200Solid","Haemonc"}`.
- UI: homepage → Variant Panels tab → create a vpanel by entering code, name, VAF, and genes (comma/newline separated).
- API:
  - `GET /api/vpanels?active=true|false` (requires `X-API-Key`)
  - `GET /api/vpanels/{code}`
  - `POST /api/vpanels` – create (code, name, vaf, active, genes[], allowed_panels[])
  - `PATCH /api/vpanels/{code}/active` – set active by code
  - `PATCH /api/vpanels/by-name/{name}/active` – set active by display name (errors if not unique)

CLI: manage vpanels
- Script: `python scripts/vpanel_cli.py <command>`
- Commands:
  - `list [--active true|false]`
  - `activate CODE`
  - `deactivate CODE`
  - `set-vaf CODE 0.05`
- Teaching note: the CLI uses the same DB session as the app; ensure `.env`/compose envs point to the correct database.
