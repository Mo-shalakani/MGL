# Local Integration Testing

This project now has two test layers:

- Unit tests (default): fast, no real DB required.
- Integration tests (opt-in): execute real SQL against a temporary PostgreSQL container.

## 1) Run Unit Tests (default)

```bash
pytest
```

`pytest.ini` is configured to exclude integration tests by default.

## 2) Run Integration Tests Locally

Use the helper script:

```bash
scripts/run_local_integration_tests.sh
```

What it does:

1. Boots `docker-compose.integration.yml` (isolated PostgreSQL on `127.0.0.1:55432`).
2. Restores the default dump (`7.resources/pg_dumpall_2026-02-27_0800.sql.gz`).
3. Runs `pytest -m integration tests/integration`.
4. Tears down the container/volume when finished.

## 3) Useful Variants

Skip dump restore and build a clean schema with `scripts.init_db`:

```bash
scripts/run_local_integration_tests.sh --no-dump --db-name marsgen_integration
```

Keep test DB running for inspection/debugging after tests:

```bash
scripts/run_local_integration_tests.sh --keep-db
```

Pass extra pytest filters:

```bash
scripts/run_local_integration_tests.sh -- -k runs -x
```

## 4) Environment Variables

- `RUN_INTEGRATION=1` enables integration fixtures.
- `INTEGRATION_DATABASE_URL` points tests to real Postgres.
- `API_KEY` should match your expected API key for route tests (no insecure default is used).

The script sets these automatically.

## 5) Current Integration Coverage

`tests/integration/test_auth_and_runs_integration.py` validates:

- `POST /login` against a real inserted `mdx.users` row.
- `GET /api/runs` filtering against real inserted `mdx.pools` and `mdx.runs` rows.
- API key rejection path for `GET /api/runs`.

`tests/integration/test_pools_integration.py` validates:

- Pool status transition updates and audit logging.
- Invalid transition rejection.
- Pool reset behavior (samples/runs removed; pool fields reset).

`tests/integration/test_external_importer_integration.py` validates:

- External importer payload generation from real DB rows.
- Dry-run importer branch with mocked external HTTP (`/login` only, no `/add_new_run`).
- Audit entries for import start/plan/dry-run.

## 6) Optional Live External Contract Test (Safe Mode)

This is optional and disabled by default.

Purpose:
- Verify the external API contract end-to-end using the same importer code path, while expecting the external side to be configured in dry-run mode.

Safety gates built into the test:
- Must set `RUN_EXTERNAL_CONTRACT=1`.
- Must set `EXTERNAL_CONTRACT_ASSUME_DRY_RUN=1`.
- Requires external credentials env vars.
- Refuses non-test-looking URLs unless `ALLOW_NON_TEST_EXTERNAL=1` is set.
- Fails if external response indicates commit (`201`) instead of dry-run (`200`).

Example run:

```bash
export RUN_EXTERNAL_CONTRACT=1
export EXTERNAL_CONTRACT_ASSUME_DRY_RUN=1
export EXTERNAL_API_BASE_URL="https://<your-test-external-api>"
export EXTERNAL_API_USER="<user>"
export EXTERNAL_API_PASSWORD="<password>"
export EXTERNAL_API_CALL_WITH_DRY_RUN=1

scripts/run_local_integration_tests.sh -- -m "integration and live_contract" -k external_importer_live_contract
```

## 7) Notes For Future GitHub CI

When moving to CI later, reuse this same shape:

1. Start a Postgres service container.
2. Restore dump or create a fresh DB, then run `scripts.init_db`.
3. Export `RUN_INTEGRATION=1` and `INTEGRATION_DATABASE_URL`.
4. Run `pytest -m integration`.
5. Make integration job required before deploy.

The local script is intentionally structured so those steps can map directly to a GitHub Actions job.
