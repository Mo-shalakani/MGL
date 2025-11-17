MarsGenLab — Scaffold and Demo App

Overview
- Purpose: Provide an initial, modern FastAPI + PostgreSQL scaffold implementing the MarsGenLab schema (mdx schema) with a runnable demo UI.
- Scope: Project structure, schema initializer (no Alembic), demo pages for pools/samples, and QC events.

Quick Start
- Create a Postgres database and ensure you can connect (e.g., `createdb mdx`).
- Copy `.env.example` to `.env` and set `DATABASE_URL`.
  - Local socket: `postgresql:///mdx?host=/tmp`
  - TCP: `postgresql://user:pass@127.0.0.1:5432/mdx`
- Install dependencies: `pip install -r requirements.txt`
Initialize and seed DB (script-based, no migration tool):
- `python -m scripts.init_db --reset`  (drop+recreate `mdx` schema then seed)
- or `python -m scripts.init_db`       (idempotent create+seed without dropping)
  - Creates schema/tables/views and seeds admin + demo data

Run the app
- Set env (example):
  - `export DATABASE_URL=postgresql:///mdx?host=/tmp`
  - `export SECRET_KEY=dev-change-me`
- Start server: `uvicorn app.main:app --reload`
- Visit: http://localhost:8000/login (use the seeded admin credentials)

Import a new samplesheet (create pool/run/samples)
- Set DB env: `export DATABASE_URL=postgresql:///mdx?host=/tmp`
- Run: `python -m scripts.import_samplesheet --file /absolute/path/to/samplesheet.csv --pool Pool_9999`
  - Omitting `--pool` derives the pool code from `pool_id`/`proj_id` columns
  - The script creates the pool if needed, upserts the run(s) from `run_id`, and inserts samples
  - Revisit the Pool page to see the new run reflected in summaries

Troubleshooting
- Error: `FATAL: role "USER" does not exist` → Your `DATABASE_URL` still contains a placeholder. Replace `USER`/`PASSWORD` with your actual Postgres username and password.
- Error creating extensions (citext/uuid-ossp): The initializer will skip these if privileges are missing; you can install them later with a superuser.
- Can’t connect: Verify host, port, and that the database `mdx` exists: `createdb mdx` (use a role that has permission or a superuser).

Inspect with psql
- Use a psql-friendly URL (no SQLAlchemy driver suffix), e.g.: `export PSQL_URL=postgresql://postgres:postgres@127.0.0.1:5432/mdx`
- List schemas and tables:
  - `psql "$PSQL_URL" -c "\dn+"`
  - `psql "$PSQL_URL" -c "\dt mdx.*"`
  (Schema is created by `scripts/init_db.py`; there is no separate migration history.)

Configuration
- Database URL: Set `DATABASE_URL` (e.g., `postgresql:///mdx?host=/tmp` or `postgresql://user:pass@127.0.0.1:5432/mdx`). The app normalizes to psycopg automatically.
- Search path: The app sets `search_path` to `mdx, public`; the initializer creates all objects schema-qualified under `mdx`.
- Extensions: `citext` and `uuid-ossp` are created if available; missing privileges are tolerated.

Contents
- `scripts/init_db.py`: Initializer and seeder (with optional --reset).
- `scripts/import_multiqc.py`: Parser that ingests MultiQC_data via the API.
- `docs/DEVELOPER_NOTES.md`: Notes explaining decisions and best practices for junior devs.
- `MGL_database.sql`: Original SQL for reference (not executed directly by the app).

Docker Deployment
- Prerequisites: Docker and Docker Compose v2 installed.
- Build and start services:
  - `docker compose up -d --build`
- Initialize the database schema and seed admin user:
  - `docker compose exec app python -m scripts.init_db`               # idempotent create
  - or `docker compose exec app python -m scripts.init_db --reset`    # drop+recreate mdx schema
  - Seeding samples from a CSV (optional):
    - Place your samplesheet under `./MultiQC_data` or elsewhere and mount it, then run:
    - `docker compose exec app python -m scripts.init_db --reset --seed-samplesheet /data/MultiQC_data/Pool_3846.hpc.csv`
- Open the app:
  - http://localhost:8000/login
  - Admin creds printed by the initializer (defaults to `admin@example.com` / `admin123`).

Images and Compose layout
- App image: `Dockerfile` (Python 3.12, Uvicorn). Runs `uvicorn app.main:app` on port 8000.
- DB image: `docker/db/Dockerfile` (Postgres 16). Includes a minimal init script to create the `mdx` schema.
- `docker-compose.yml` wires:
  - `db` service with persistent volume `db-data` and healthcheck.
  - `app` service with env vars for DB/secret/API key and read-only mounts for data roots:
    - `./MultiQC_data` mounted at `/data/MultiQC_data`
    - `./qc-coverage-data` mounted at `/data/qc-coverage-data`

Environment variables (compose)
- `DATABASE_URL`: `postgresql+psycopg://mdx:mdx@db:5432/mdx` (default in compose).
- `SECRET_KEY`: set to a strong random value for session signing.
- `API_KEY`: shared secret for ingestion endpoints.
- `MULTIQC_ROOT` / `QC_COVERAGE_ROOT`: on-container paths for server-side imports.

Operational notes
- The DB init SQL in the DB image only creates the `mdx` schema. The full schema/tables/views are created by `scripts/init_db.py` in the app container. This keeps schema logic in one place and avoids drift.
- `--reset` drops the `mdx` schema; starting from now, it does NOT auto-reseed from `Pool_3846.hpc.csv` unless `--seed-samplesheet` or `SAMPLESHEET` is provided.
- For production, consider:
  - Swapping `uvicorn` for a process manager (e.g., `gunicorn -k uvicorn.workers.UvicornWorker`).
  - Externalizing secrets via a `.env` file referenced by compose (`env_file:`).
  - Backups for the `db-data` volume and tightening Postgres auth.

MultiQC Storage Design
- We store the canonical `multiqc_data.json` as JSONB under `mdx.mqc_multiqc_data(data jsonb)`. This file already aggregates module outputs, making per-module tables redundant.
- Rationale: JSONB is resilient to schema variance across MultiQC versions and modules. For query performance, add functional indexes on specific JSON paths later as needed.
- If you previously seeded per-file tables, re-run the initializer with `--reset` to drop them and recreate only `mqc_multiqc_data`.

Ingestion API
- Endpoints:
  - `POST /api/mqc/ingest` (client provides JSON rows/data)
  - `POST /api/import/pool` (server-side import from filesystem roots)
- Auth: header `X-API-Key` must match `API_KEY` in `.env`.
- Payloads:
  - Single JSON only: `{ "file_type": "multiqc_data", "data": {..} }`
- Allowed `file_type` value: `multiqc_data` only.

CLI Importers

MultiQC (general stats)
- Environment:
  - `export API_URL=http://localhost:8000`
  - `export API_KEY=dev-api-key`
  - `export MULTIQC_ROOT=MultiQC_data`  # root folder containing per-pool subfolders
- Single pool: `python -m scripts.import_multiqc --pool Pool_3846`
- All pools under root: `python -m scripts.import_multiqc`
- Legacy (single path): `python -m scripts.import_multiqc --path /abs/path/to/MultiQC_data`

QC Coverage (aligned reads/bases and average coverage)
- Environment:
  - `export API_URL=http://localhost:8000`
  - `export API_KEY=dev-api-key`
  - `export QC_COVERAGE_ROOT=qc-coverage-data`  # root folder containing per-pool subfolders
- Single pool: `python -m scripts.import_qc_coverage --pool Pool_3846`
- All pools under root: `python -m scripts.import_qc_coverage`
- Legacy (single folder): `python -m scripts.import_qc_coverage --path /abs/path/to/qc-coverage-data/Pool_3846`

Folder layout conventions
- MultiQC: `${MULTIQC_ROOT}/${POOL_CODE}/multiqc_data.json`
- Coverage: `${QC_COVERAGE_ROOT}/${POOL_CODE}/*.csv` (row-style CSVs like `COVERAGE SUMMARY,,Aligned reads in QC coverage region,31518752,80.66`)

Server-side import endpoint
- Configure roots (on server):
  - `export MULTIQC_ROOT=/data/MultiQC_data`
  - `export QC_COVERAGE_ROOT=/data/qc-coverage-data`
- Trigger an import for a pool (from a client):
  - `curl -X POST "$API_URL/api/import/pool" \
      -H "X-API-Key: $API_KEY" -H "Content-Type: application/json" \
      -d '{"pool_code":"Pool_3846", "import_multiqc":true, "import_coverage":true}'`
- Behavior: The server scans the pool folders under the configured roots and ingests MultiQC `multiqc_data.json` and all coverage CSVs for that pool.

Auto-import watcher (optional)
- Environment:
  - `export API_URL=http://localhost:8000`
  - `export API_KEY=dev-api-key`
  - `export MULTIQC_ROOT=MultiQC_data`
  - `export QC_COVERAGE_ROOT=qc-coverage-data`
  - `export WATCH_POLL=15`  # seconds
- Run for a single pool: `python -m scripts.watch_imports --pool Pool_3846`
- Run for all pools: `python -m scripts.watch_imports`
- Behavior: Polls roots for new/updated `multiqc_data.json` or coverage CSVs per pool and auto-imports. Tracks last-seen mtimes in `.import_watch_state.json`.

Next Steps (suggested)
- Map core ORM models with `schema='mdx'` or set `search_path` on connect.
- Implement the initial vertical slice: login, `/` pools list (from `v_pool_summary`).
