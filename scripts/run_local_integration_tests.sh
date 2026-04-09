#!/usr/bin/env bash
set -euo pipefail

# Local integration test runner.
#
# What this script does:
# 1) Boots an isolated Postgres instance from docker-compose.integration.yml
# 2) Optionally restores a pg_dumpall SQL dump
# 3) Runs pytest integration tests against that database
#
# Teaching note:
# - Integration tests are opt-in and separate from the default unit test flow.
# - This script avoids touching your local development DB in docker-compose.local.yml.

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

COMPOSE_FILE="docker-compose.integration.yml"
COMPOSE_PROJECT_NAME_TEST="${COMPOSE_PROJECT_NAME_TEST:-marsgenbasic_test}"
DB_SERVICE="db"
DB_HOST="127.0.0.1"
DB_PORT="55432"
DB_USER="postgres"
DB_PASS="postgres"

# Default uses your checked-in latest dump file.
DUMP_FILE_DEFAULT="7.resources/pg_dumpall_2026-02-27_0800.sql.gz"
DUMP_FILE="$DUMP_FILE_DEFAULT"
USE_DUMP="1"
KEEP_DB="0"

# When restoring a pg_dumpall, db name is expected to come from the dump (usually mdx).
INTEGRATION_DB_NAME="${INTEGRATION_DB_NAME:-mdx}"
PYTEST_ARGS=()

usage() {
  cat <<'EOF'
Usage:
  scripts/run_local_integration_tests.sh [options] [-- <extra pytest args>]

Options:
  --no-dump               Build a fresh schema with scripts/init_db.py instead of restoring dump.
  --dump <path>           Restore this SQL/SQL.GZ dump file (default: 7.resources/pg_dumpall_2026-02-27_0800.sql.gz).
  --db-name <name>        Database name for tests (default: mdx).
  --keep-db               Keep test DB container running after tests.
  --project-name <name>   Override isolated compose project name (default: marsgenbasic_test).
  -h, --help              Show this help text.

Examples:
  scripts/run_local_integration_tests.sh
  scripts/run_local_integration_tests.sh --no-dump --db-name marsgen_integration
  scripts/run_local_integration_tests.sh -- --maxfail=1 -k auth
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --no-dump)
      USE_DUMP="0"
      shift
      ;;
    --dump)
      DUMP_FILE="${2:-}"
      if [[ -z "$DUMP_FILE" ]]; then
        echo "ERROR: --dump requires a file path"
        exit 2
      fi
      shift 2
      ;;
    --db-name)
      INTEGRATION_DB_NAME="${2:-}"
      if [[ -z "$INTEGRATION_DB_NAME" ]]; then
        echo "ERROR: --db-name requires a value"
        exit 2
      fi
      shift 2
      ;;
    --keep-db)
      KEEP_DB="1"
      shift
      ;;
    --project-name)
      COMPOSE_PROJECT_NAME_TEST="${2:-}"
      if [[ -z "$COMPOSE_PROJECT_NAME_TEST" ]]; then
        echo "ERROR: --project-name requires a value"
        exit 2
      fi
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    --)
      shift
      PYTEST_ARGS+=("$@")
      break
      ;;
    *)
      PYTEST_ARGS+=("$1")
      shift
      ;;
  esac
done

dc_test() {
  docker compose -p "$COMPOSE_PROJECT_NAME_TEST" -f "$COMPOSE_FILE" "$@"
}

cleanup() {
  if [[ "$KEEP_DB" == "0" ]]; then
    dc_test down -v >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT

if [[ "$KEEP_DB" == "0" ]]; then
  dc_test down -v >/dev/null 2>&1 || true
fi

dc_test up -d "$DB_SERVICE"

echo "Waiting for test Postgres to become healthy..."
for i in $(seq 1 40); do
  if dc_test exec -T "$DB_SERVICE" pg_isready -U "$DB_USER" -d postgres >/dev/null 2>&1; then
    break
  fi
  sleep 1
  if [[ "$i" == "40" ]]; then
    echo "ERROR: Postgres did not become ready in time"
    exit 1
  fi
done

if [[ "$USE_DUMP" == "1" ]]; then
  if [[ ! -f "$DUMP_FILE" ]]; then
    echo "ERROR: dump file not found: $DUMP_FILE"
    exit 1
  fi
  echo "Restoring dump into isolated test container: $DUMP_FILE"
  if [[ "$DUMP_FILE" == *.gz ]]; then
    gzip -dc "$DUMP_FILE" | dc_test exec -T "$DB_SERVICE" psql -U "$DB_USER" -d postgres
  else
    dc_test exec -T "$DB_SERVICE" psql -U "$DB_USER" -d postgres < "$DUMP_FILE"
  fi
else
  echo "Creating fresh integration schema in database: $INTEGRATION_DB_NAME"
  dc_test exec -T "$DB_SERVICE" psql -U "$DB_USER" -d postgres -v ON_ERROR_STOP=1 -c "DROP DATABASE IF EXISTS ${INTEGRATION_DB_NAME};"
  dc_test exec -T "$DB_SERVICE" psql -U "$DB_USER" -d postgres -v ON_ERROR_STOP=1 -c "CREATE DATABASE ${INTEGRATION_DB_NAME};"
  DATABASE_URL="postgresql+psycopg://${DB_USER}:${DB_PASS}@${DB_HOST}:${DB_PORT}/${INTEGRATION_DB_NAME}" \
    python -m scripts.init_db
fi

SQLA_DATABASE_URL="postgresql+psycopg://${DB_USER}:${DB_PASS}@${DB_HOST}:${DB_PORT}/${INTEGRATION_DB_NAME}"
export RUN_INTEGRATION=1
export INTEGRATION_DATABASE_URL="$SQLA_DATABASE_URL"
export API_KEY="${API_KEY:-integration-test-api-key}"

echo "Running integration tests against: $INTEGRATION_DATABASE_URL"
pytest -m integration tests/integration "${PYTEST_ARGS[@]}"
