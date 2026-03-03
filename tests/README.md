# Tests Runbook

This repository uses two main test layers and one optional contract layer.

## 1) Unit Tests (default)

Run:

```bash
pytest
```

Behavior:

- Fast, isolated tests.
- No Docker or external systems required.
- `pytest.ini` excludes integration tests by default (`-m "not integration"`).

## 2) Integration Tests (local, real Postgres)

Run:

```bash
scripts/run_local_integration_tests.sh
```

Behavior:

- Starts isolated Postgres via `docker-compose.test.yml`.
- Restores `7.resources/pg_dumpall_2026-02-27_0800.sql.gz`.
- Runs `pytest -m integration tests/integration`.
- Cleans up isolated test project (`marsgenbasic_test`) after run.

Useful options:

```bash
scripts/run_local_integration_tests.sh --no-dump --db-name marsgen_integration
scripts/run_local_integration_tests.sh --keep-db
scripts/run_local_integration_tests.sh -- -k pools -x
```

## 3) Optional Live External Contract Test

This is intentionally not part of normal runs.

Purpose:

- Validate our external importer contract against the real external API endpoint.
- Live contract test sends `POST /add_new_run?dry_run=true`.

Safety requirements:

1. Confirm external API is configured for dry-run behavior.
2. Set all required env vars.
3. Run only targeted live-contract tests.

Example:

```bash
export RUN_EXTERNAL_CONTRACT=1
export EXTERNAL_CONTRACT_ASSUME_DRY_RUN=1
export EXTERNAL_API_BASE_URL="https://<test-api>"
export EXTERNAL_API_USER="<user>"
export EXTERNAL_API_PASSWORD="<password>"
export EXTERNAL_API_CALL_WITH_DRY_RUN=1

scripts/run_local_integration_tests.sh -- -m "integration and live_contract" -k external_importer_live_contract
```

Additional safety gate:

- If URL does not look like a test endpoint, set `ALLOW_NON_TEST_EXTERNAL=1` explicitly.

## 4) Marker Reference

- `integration`: requires real Postgres and explicit run path.
- `live_contract`: calls external systems; explicit opt-in only.

## 5) Recommended Team Convention

Common pattern across projects:

1. Keep a short test section in the root README for discoverability.
2. Keep detailed execution/safety docs in `tests/README.md`.
3. Keep integration helpers scripted (`scripts/run_local_integration_tests.sh`) so everyone runs the same flow.

This repo now follows that pattern.
