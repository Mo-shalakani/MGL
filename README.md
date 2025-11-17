MarsGenLab — Docker Quick Guide

Overview
- Purpose: Web UI + API for bioinformatics sample management and QC.
- Stack: FastAPI, PostgreSQL, SQLAlchemy 2.x, Jinja2. Packaged with Docker Compose.

Start the app
- Dev (Uvicorn):
  - `docker compose up -d --build`
  - App: http://localhost:8000/login
- Prod-like (Gunicorn):
  - `cp docker/app.env.example docker/app.env` and set a strong `SECRET_KEY` (e.g., `openssl rand -hex 32`).
  - `docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build`
  - App: http://localhost:8000/login

Seed or reset the database
- Create schema and admin user:
  - Dev: `docker compose exec app python -m scripts.init_db`
  - Prod: `docker compose -f docker-compose.yml -f docker-compose.prod.yml exec app python -m scripts.init_db`
- Drop and recreate `mdx` schema (destructive, safe in dev):
  - Add `--reset` to the above command.
- Seed from a samplesheet CSV (optional):
  - Place your CSVs under `./Samplesheets` (mounted to `/data/samplesheets` in the container).
  - Dev: `docker compose exec app python -m scripts.init_db --reset --seed-samplesheet /data/samplesheets/Pool_3846.hpc.csv`
  - Prod: `docker compose -f docker-compose.yml -f docker-compose.prod.yml exec app python -m scripts.init_db --reset --seed-samplesheet /data/samplesheets/Pool_3846.hpc.csv`
- Defaults: admin `admin@example.com` / `admin123` unless overridden via env.

Environment variables
- Dev compose (inline on service `app`):
  - `DATABASE_URL=postgresql+psycopg://mdx:mdx@db:5432/mdx`
  - `SECRET_KEY=change-me` (use a strong value for any non-local usage)
  - `API_KEY=dev-api-key`
  - `MULTIQC_ROOT=/data/MultiQC_data`
  - `QC_COVERAGE_ROOT=/data/qc-coverage-data`
- Prod overlay (`env_file:`):
  - `docker/app.env` (copy from `docker/app.env.example` and edit)
  - At minimum set `SECRET_KEY` to a strong secret and review the other values.

Run imports
- MultiQC (general stats):
  - Dev (single pool): `docker compose exec app python -m scripts.import_multiqc --pool Pool_3846`
  - Dev (all pools): `docker compose exec app python -m scripts.import_multiqc`
  - Prod (single pool): `docker compose -f docker-compose.yml -f docker-compose.prod.yml exec app python -m scripts.import_multiqc --pool Pool_3846`
- QC coverage metrics (CSV):
  - Dev (single pool): `docker compose exec app python -m scripts.import_qc_coverage --pool Pool_3846`
  - Dev (all pools): `docker compose exec app python -m scripts.import_qc_coverage`
  - Prod (single pool): `docker compose -f docker-compose.yml -f docker-compose.prod.yml exec app python -m scripts.import_qc_coverage --pool Pool_3846`

Volumes and paths
- PostgreSQL data: `./docker/db/data` → `/var/lib/postgresql/data` (cluster at `/var/lib/postgresql/data/pgdata`)
- MultiQC data: `./MultiQC_data` → `/data/MultiQC_data`
- Coverage CSVs: `./qc-coverage-data` → `/data/qc-coverage-data`
- Samplesheets: `./Samplesheets` → `/data/samplesheets`

Useful commands
- View app logs: `docker compose logs -f app`
- Stop services: `docker compose down`
- Remove services and data (destructive): `docker compose down -v` and remove `./docker/db/data/pgdata`
- Health endpoint: http://localhost:8000/healthz

Notes
- The database schema is created by `scripts/init_db.py` (no Alembic yet).
- `--reset` does not auto-seed `Pool_3846.hpc.csv` unless you pass `--seed-samplesheet` or set `SAMPLESHEET`.
- For production hardening: tune Gunicorn workers/timeouts, move secrets to a secure store, and enable backups for the database volume.
