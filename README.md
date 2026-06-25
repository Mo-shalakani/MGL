# MarsGenLab README

MarsGenLab is a FastAPI + PostgreSQL web application for pool/sample intake, QC ingestion, workflow submission, and report generation.

## 1) Installation & Setup

### Prerequisites
- Docker + Docker Compose available on the host.
- This repository checked out on the host.

### Local Development Setup
- Start services:
```bash
docker compose -f docker-compose.local.yml up -d --build
```
- App URL: `http://localhost:8787/login`

- TrendA is checked into this repo under `trenda/`. The local app serves it
  from `/app/trenda`, so you no longer need a sibling `../TrendA-1` checkout.
  To regenerate the TrendA pages from MGL's database:
```bash
docker compose -f docker-compose.local.yml exec app python -m trenda
```

- Initialize database schema + seed reference tables:
```bash
docker compose -f docker-compose.local.yml exec app python -m scripts.init_db
```

- Schema reset via `scripts.init_db --reset` is disabled for production safety.
- For destructive resets, recreate the database/container explicitly and then run:
```bash
docker compose -f docker-compose.local.yml exec app python -m scripts.init_db
```

### Dev Setup With Isolated DB Storage
- If you want development data isolated from the shared repo path, use the test compose file:
```bash
docker compose -f docker-compose.test.yml up -d --build
```
- This keeps Postgres data in a Docker named volume instead of `./docker/db/data`, so the DB no longer depends on the checkout directory.
- App URL: `http://localhost:8000/login`
- Initialize database schema + seed reference tables:
```bash
docker compose -f docker-compose.test.yml exec app python -m scripts.init_db
```
- If you ever want to wipe just the dev DB, remove the named volume:
```bash
docker volume rm marsgenlab_test_pgdata
```

### Production Setup
- Prepare env file:
```bash
cp docker/app.env.example docker/app.env
```
- Set at minimum:
  - `SECRET_KEY` (strong random)
  - `API_KEY`
  - `DATABASE_URL`
  - remote paths/hosts as needed

- Start services:
```bash
docker compose -f docker-compose.prod.yml up -d --build
```
- App URL (default compose mapping): `http://localhost:8000/login`

- Initialize DB in prod container:
```bash
docker compose -f docker-compose.prod.yml exec app python -m scripts.init_db
```

### Important Operational Note
- `app`, `templates`, and `static` are bind-mounted in local, but `scripts/` is copied into the image.
- If you change `scripts/*.py` (for example `scripts/init_db.py`), rebuild before running in container:
```bash
docker compose -f docker-compose.local.yml build app
# or
docker compose -f docker-compose.prod.yml build app
```

### Testing

Quick commands:

- Unit tests (default, fast): `pytest`
- All integration tests (local Docker Postgres): `scripts/run_local_integration_tests.sh`
- Optional live external contract test (explicit opt-in only): see `tests/README.md`

Test markers:

- `integration`: real Postgres integration tests
- `live_contract`: external system contract checks (not run by default)

Documentation:

- Test runbook (recommended day-to-day reference): `tests/README.md`
- Local integration architecture and CI-forward notes: `docs/LOCAL_INTEGRATION_TESTING.md`

---

## 2) Full API Endpoint List (CLI-callable) + Examples

### Common CLI Environment
Use these once per shell to keep commands short:

```bash
# Local defaults
export API_URL=http://localhost:8787
export API_KEY="$(openssl rand -hex 32)"

# Prod example
# export API_URL=http://localhost:8000
# export API_KEY='<your-prod-api-key>'
```

### Health
#### GET `/healthz` (no API key)
```bash
curl -s "$API_URL/healthz"
```

### Runs API (`/api/runs`)
All endpoints require header `X-API-Key`.

#### GET `/api/runs`
Query params:
- `q` (optional substring match)
- `pool_code` (optional)
- `limit` (default 50, max 200)
- `offset` (default 0)

```bash
curl -s "$API_URL/api/runs?limit=20&offset=0" \
  -H "X-API-Key: $API_KEY"
```

```bash
curl -s "$API_URL/api/runs?q=20251114&pool_code=Pool_3846" \
  -H "X-API-Key: $API_KEY"
```

#### GET `/api/runs/{run_name}`
```bash
curl -s "$API_URL/api/runs/20251114_LH00575_0126_A22FYHKLT1" \
  -H "X-API-Key: $API_KEY"
```

### Pools API (`/api/pools`)
All endpoints require header `X-API-Key`.

#### PATCH `/api/pools/{pool_code}/status`
Body:
- `status` (one of `sequencing|pipeline|completed|failed`)
- `reason` (optional)
- `force` (optional bool)

```bash
curl -s -X PATCH "$API_URL/api/pools/Pool_3846/status" \
  -H "X-API-Key: $API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"status":"pipeline","reason":"manual submit","force":false}'
```

#### POST `/api/pools/{pool_code}/reset`
Force reset pool data (keeps pool row, deletes runs/samples, resets status/pipeline/run_folder_id).

```bash
curl -s -X POST "$API_URL/api/pools/Pool_3846/reset" \
  -H "X-API-Key: $API_KEY"
```

### Panels API (`/api/panels`)
All endpoints require header `X-API-Key`.

#### GET `/api/panels`
```bash
curl -s "$API_URL/api/panels" \
  -H "X-API-Key: $API_KEY"
```

#### POST `/api/panels`
Body:
- `ngs_panel` (required)
- `ngs_bed_file` (required; absolute or relative to `RESOURCES_LOCATION`)
- `version` (optional; auto-increments if omitted)
- `ngs_panel_full_name` (optional)

```bash
curl -s -X POST "$API_URL/api/panels" \
  -H "X-API-Key: $API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "ngs_panel":"SOLID_CORE",
    "ngs_bed_file":"RMH200Solid.v3.0.bed",
    "version":"3.0",
    "ngs_panel_full_name":"RMH200 Solid v3"
  }'
```

### Virtual Panels API (`/api/vpanels`)
All endpoints require header `X-API-Key`.

#### GET `/api/vpanels`
Optional query: `active=true|false`

```bash
curl -s "$API_URL/api/vpanels?active=true" \
  -H "X-API-Key: $API_KEY"
```

#### GET `/api/vpanels/by-name-version?name=...&version=...`
```bash
curl -s "$API_URL/api/vpanels/by-name-version?name=RMH200Solid&version=3.0" \
  -H "X-API-Key: $API_KEY"
```

#### POST `/api/vpanels`
Body:
- `name` (required in practice)
- `vaf` (`0..1`)
- `active` (optional bool)
- `genes` (required non-empty array)
- `allowed_panels` (optional array of versioned labels)

```bash
curl -s -X POST "$API_URL/api/vpanels" \
  -H "X-API-Key: $API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "name":"MyPanel v1.0",
    "vaf":0.05,
    "active":true,
    "genes":["TP53","KRAS"],
    "allowed_panels":["RMH200Solidv3.0"]
  }'
```

#### PATCH `/api/vpanels/by-name/{name}/active`
```bash
curl -s -X PATCH "$API_URL/api/vpanels/by-name/MyPanel/active" \
  -H "X-API-Key: $API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"active":false}'
```

#### PATCH `/api/vpanels/by-name-version/active?name=...&version=...`
```bash
curl -s -X PATCH "$API_URL/api/vpanels/by-name-version/active?name=MyPanel&version=1.0" \
  -H "X-API-Key: $API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"active":true}'
```

### Import API (`/api/import`)
All endpoints require header `X-API-Key`.

#### POST `/api/import/samplesheet`
Body:
- `file` (absolute path or relative to `SAMPLESHEETS_ROOT`)
- `pool_code` (optional if derivable from CSV)
- `pool_name` (optional)
- `pipeline` (optional, default `demo`)

```bash
curl -s -X POST "$API_URL/api/import/samplesheet" \
  -H "X-API-Key: $API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"file":"Pool_3846.hpc.csv","pool_code":"Pool_3846","pipeline":"Somatic"}'
```

#### POST `/api/import/interop-lanes`
Body:
- `run_folder` (absolute path or relative to `INTEROP_ROOT`)
- `pool_code` (optional)
- `advance_status` (optional, default `true`)

```bash
curl -s -X POST "$API_URL/api/import/interop-lanes" \
  -H "X-API-Key: $API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"run_folder":"20251114_LH00575_0126_A22FYHKLT1","pool_code":"Pool_3846"}'
```

#### POST `/api/import/interop`
Body:
- `run_folder`
- `pool_code` (optional)
- `advance_status` (optional, default `true`)

```bash
curl -s -X POST "$API_URL/api/import/interop" \
  -H "X-API-Key: $API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"run_folder":"20251114_LH00575_0126_A22FYHKLT1","pool_code":"Pool_3846"}'
```

#### POST `/api/import/pool`
Body:
- `pool_code`
- `import_multiqc` (default `true`)
- `import_coverage` (default `true`)
- `advance_status` (default `true`)

```bash
curl -s -X POST "$API_URL/api/import/pool" \
  -H "X-API-Key: $API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"pool_code":"Pool_3846","import_multiqc":true,"import_coverage":true}'
```

#### POST `/api/import/full`
Orchestrates samplesheet + interop + optional total + QC imports.

Body:
- `pool_code`
- `samplesheet_file`
- `run_folder`
- `import_interop_total` (default `false`)
- `import_multiqc` (default `true`)
- `import_coverage` (default `true`)

```bash
curl -s -X POST "$API_URL/api/import/full" \
  -H "X-API-Key: $API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "pool_code":"Pool_3846",
    "samplesheet_file":"Pool_3846.hpc.csv",
    "run_folder":"20251114_LH00575_0126_A22FYHKLT1",
    "import_interop_total":false,
    "import_multiqc":true,
    "import_coverage":true
  }'
```

### MultiQC API (`/api/mqc`)
All endpoints require header `X-API-Key`.

#### POST `/api/mqc/ingest`
Two supported modes:
- `file_type="multiqc_data"` with `data` payload
- `file_type="qc_coverage"` with `rows` payload

Example: multiqc data ingest
```bash
curl -s -X POST "$API_URL/api/mqc/ingest" \
  -H "X-API-Key: $API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"file_type":"multiqc_data","data":{"report_saved_raw_data":{}}}'
```

Example: coverage ingest
```bash
curl -s -X POST "$API_URL/api/mqc/ingest" \
  -H "X-API-Key: $API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "file_type":"qc_coverage",
    "rows":[
      {
        "sample_name":"SAMPLE001",
        "aligned_bases_pct":95.1,
        "avg_alignment_cov":123.4,
        "aligned_reads_pct":97.8
      }
    ]
  }'
```

#### POST `/api/mqc/reprocess`
Body:
- `import_id` (optional; if omitted, latest import is used)

```bash
curl -s -X POST "$API_URL/api/mqc/reprocess" \
  -H "X-API-Key: $API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"import_id": 42}'
```

---

## 3) Manual SQL Access via Docker

### Local Stack
Interactive psql shell:
```bash
docker compose -f docker-compose.local.yml exec db psql -U mdx -d mdx
```

One-off SQL:
```bash
docker compose -f docker-compose.local.yml exec db \
  psql -U mdx -d mdx -c "SELECT now();"
```

### Prod Stack
Interactive psql shell:
```bash
docker compose -f docker-compose.prod.yml exec db psql -U mdx -d mdx
```

One-off SQL:
```bash
docker compose -f docker-compose.prod.yml exec db \
  psql -U mdx -d mdx -c "SELECT count(*) FROM mdx.samples;"
```

### Useful `psql` Commands
- List schemas: `\dn`
- List tables: `\dt mdx.*`
- Describe table: `\d+ mdx.samples`
- Expanded output: `\x on`
- Quit: `\q`

### Quick Sanity Queries
```sql
SELECT count(*) AS pools FROM mdx.pools;
SELECT count(*) AS runs FROM mdx.runs;
SELECT count(*) AS samples FROM mdx.samples;
SELECT count(*) AS vpanels FROM mdx.vpanels;
```

---

## 4) Extra Operational Guidance (Recommended)

### Logs & Health
- Follow app logs:
```bash
docker compose -f docker-compose.local.yml logs -f app
# or
# docker compose -f docker-compose.prod.yml logs -f app
```
- Health check:
```bash
curl -s "$API_URL/healthz"
```

### Pool & Sample Progression
This section describes how pools/samples move through states and what conditions must be met.

Pool status progression (typical):
- `sequencing` -> `pipeline`
- `pipeline` -> `completed`
- `completed` -> `processed` (UI process action)

Sample status progression (typical):
- `processing` -> `complete` (sample watcher)
- `complete`/`failed` may be updated by later workflows/importers

#### `sequencing` -> `pipeline` (pool)
Can happen when:
- You call `PATCH /api/pools/{pool_code}/status` with `status=\"pipeline\"`, or
- Run watcher imports InterOp and advances status.

Requirements/checks:
- Transition must be valid (unless `force=true` in API call).
- Pipeline submission may be attempted via remote wrapper on this transition.

#### `pipeline` phase behavior
Two watchers are relevant:

1) Sample watcher (`SAMPLES_WATCH_ENABLED`)
- Looks at pools in `pipeline`.
- Marks samples from `processing` to `complete` when sample IDs are absent from remote queue output.

2) Pipeline watcher (`PIPELINE_WATCH_ENABLED`)
- Looks at pools in `pipeline`.
- If any sample is still `processing`, pool will not advance.
- Submits/monitors MultiQC job via remote wrapper.
- Advances to `completed` only after:
  - no blocking running jobs for that pool, and
  - MultiQC output JSON exists at:
    - `<REPORT_FORMATTER_ROOT>/001.reports/<Pool_ID>/Stats/MultiQC/<Pool_ID>.multiqc.report_data/multiqc_data.json`
  - then imports MultiQC + coverage (`/api/import/pool` path) with `advance_status=true`.

#### `completed` -> `processed` (pool)
Triggered by UI `Process Pool` action on Pool Detail page.

Requirements/checks:
- Pool must be `completed`.
- Pipeline type must be one of: `somatic`, `germline`, `cfdna`.
- Action starts downstream background tasks depending on pipeline type and then marks pool as `processed`.

#### Common reasons pools get stuck in `pipeline`
- `SAMPLES_WATCH_ENABLED=false` so samples stay `processing`.
- `PIPELINE_WATCH_ENABLED=false`.
- Remote queue access/config issues (`REMOTE_SUBMIT_ENABLED`, SSH host/user/password, wrapper path).
- MultiQC output JSON not created at expected path.
- MultiQC submitted once but never finished or never wrote output files.

### Database Reset/Seed Safety
- `scripts/init_db.py --reset` is disabled for production safety.
- Use forward migrations (Alembic) and explicit DB restore/recreate workflows for destructive changes.
- `--seed-samplesheet` is optional; without it you get schema + reference/admin seed only.

### Backups (simple container-level)
Create backup:
```bash
docker compose -f docker-compose.prod.yml exec db \
  pg_dump -U mdx -d mdx -Fc -f /tmp/mdx.dump

docker compose -f docker-compose.prod.yml cp db:/tmp/mdx.dump ./mdx.dump
```

Restore backup:
```bash
docker compose -f docker-compose.prod.yml cp ./mdx.dump db:/tmp/mdx.dump

docker compose -f docker-compose.prod.yml exec db \
  pg_restore -U mdx -d mdx --clean --if-exists /tmp/mdx.dump
```

### Alembic Migration Workflow (Local)
We keep `scripts/init_db.py` for bootstrap and use Alembic for ordered forward migrations.

1. Restore a safe DB snapshot (example dump from `7.resources/pg_dumpall_2026-02-27_0800.sql.gz`).
2. Stamp baseline revision:
```bash
alembic stamp 20260303_0001
```
3. Apply migrations:
```bash
alembic upgrade head
```

`20260303_0002_sync_vpanels_from_csv` behavior:
- Reads `7.resources/vpanels.csv`.
- Discovers active master rows for `RMH200Solid` and `Haemonc` from `mdx.vpanels`.
- Attempts both variants for each CSV row; skips variants when genes are missing from the master gene list.
- Resets VAF by panel type (`0.03` RMH200Solid, `0.01` Haemonc).
- Deactivates DB rows not present in the desired CSV-derived set.
- Attempts `samples.vpanel_id` remaps to active replacements when unambiguous; otherwise keeps existing inactive links.
- Writes audit entries and a migration report JSON under `001.reports/` (or `VPANEL_MIGRATION_REPORT_DIR` if set).

### Known Architecture Notes
- Bootstrap is script-based (`scripts/init_db.py`); forward migrations are Alembic-managed.
- For live environments, apply schema changes cautiously and test on staging first.
- If you edit scripts used in containers, rebuild image before running them.

### Handy CLI Helpers
- Virtual Panel direct DB CLI:
```bash
python scripts/vpanel_cli.py list
python scripts/vpanel_cli.py set-vaf <vpanel_id> <new_vaf>
```
- API-backed panels CLI:
```bash
python -m scripts.panels_cli list
python -m scripts.panels_cli add --ngs-panel SOLID_CORE --bed RMH200Solid.v3.0.bed --version 3.0
```
