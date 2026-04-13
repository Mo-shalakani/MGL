# `user_scripts`

Small, operator-focused CLI entrypoints for calling MarsGenLab's existing HTTP API.

## Why this folder exists

The repo already has a `scripts/` folder, but it mixes API clients, local database utilities, import helpers, and one-off maintenance commands.

`user_scripts/` is intended to be narrower:
- scripts a user can run directly from the CLI,
- scripts that call the running app over HTTP,
- scripts that are safe to use against the real application when given the correct API URL and API key.

Teaching note:
- Keeping HTTP client scripts separate from DB-direct maintenance scripts reduces the chance that an operator reaches for the wrong tool.
- It also forces us to think about which operations are actually supported by the app contract, rather than silently bypassing rules with direct SQL.

## How env selection works

These scripts do **not** guess from the running container.

Instead, they follow the same env-file convention as the repo's Docker Compose files:
- `--env local` -> `docker/app.env.local`
- `--env prod` -> `docker/app.env`
- `--env test` -> `docker/app.env.test`

Why this is the right default:
- the app's `API_KEY` is defined in those files,
- the CLI can safely read the same file the app was started with,
- you can still override anything explicitly with `--env-file`, `--api-url`, or `--api-key`.

Resolution order is:
1. CLI flag
2. selected docker env file
3. existing shell environment
4. built-in default API URL for the chosen env

Default API URLs are:
- `local` -> `http://127.0.0.1:8787`
- `prod` -> `http://127.0.0.1:8000`
- `test` -> `http://127.0.0.1:8000`

If your deployment is behind a different host, port, or proxy path, pass `--api-url`.

## Primary entrypoint

Use the consolidated operator CLI for discovery and day-to-day use:

```bash
python -m user_scripts.mgl --help
```

This shows the available subcommands and common examples.

The smaller scripts still exist, but `user_scripts.mgl` is the main front door.

## Existing scripts

### `pool_reset.py`
Wraps `POST /api/pools/{pool_code}/reset`.

Example:
```bash
python -m user_scripts.pool_reset Pool_3846 --env local --yes
```

### `pool_status.py`
Wraps `PATCH /api/pools/{pool_code}/status`.

Example:
```bash
python -m user_scripts.pool_status Pool_3846 pipeline --env local --reason "manual submit"
```

Forced transition example:
```bash
python -m user_scripts.pool_status Pool_3846 completed --env test --force --reason "manual override"
```

### `runs_list.py`
Wraps `GET /api/runs`.

Example:
```bash
python -m user_scripts.runs_list --env local --pool-code Pool_3846 --limit 20
```

### `run_lookup.py`
Wraps `GET /api/runs/{run_name}`.

Example:
```bash
python -m user_scripts.run_lookup 20251114_LH00575_0126_A22FYHKLT1 --env local
```

### `pool_import.py`
Wraps `POST /api/import/pool`.

Example:
```bash
python -m user_scripts.pool_import Pool_3846 --env local
```

Skip status advance example:
```bash
python -m user_scripts.pool_import Pool_3846 --env test --no-advance-status
```

### `mqc_reprocess.py`
Wraps `POST /api/mqc/reprocess`.

Example:
```bash
python -m user_scripts.mqc_reprocess --env local
```

Specific import example:
```bash
python -m user_scripts.mqc_reprocess --env prod --import-id 1234
```

## Existing API endpoints in this app

The endpoints below are already implemented and are reasonable candidates for CLI wrappers.

### Pools
- `PATCH /api/pools/{pool_code}/status`
  - Body: `{ "status": "sequencing|pipeline|completed|failed", "reason"?: str, "force"?: bool }`
  - Use for controlled pool status transitions.
- `POST /api/pools/{pool_code}/reset`
  - Force-resets a pool: deletes linked samples/runs and restores pool status to `sequencing`.
  - This matches the current app's "reset" semantics more closely than a raw SQL "set to 0".

### Runs
- `GET /api/runs`
  - Query params: `q`, `pool_code`, `limit`, `offset`
- `GET /api/runs/{run_name}`
  - Resolve run folder name to numeric run id.

### Panels
- `GET /api/panels`
- `POST /api/panels`

### Virtual Panels
- `GET /api/vpanels`
- `GET /api/vpanels/by-name-version`
- `POST /api/vpanels`
- `PATCH /api/vpanels/by-name-version/active`

### MultiQC / QC ingest
- `POST /api/mqc/ingest`
- `POST /api/mqc/reprocess`

### Import flows
- `POST /api/import/pool`
- `POST /api/import/samplesheet`
- `POST /api/import/interop`
- `POST /api/import/interop-lanes`
- `POST /api/import/full`

## Important gap: sample update API is not implemented yet

If the goal is to run a CLI command like "patch a sample status", the app does **not** currently expose the canonical sample API described in `AGENTS.md`.

Missing today:
- `GET /api/samples`
- `GET /api/samples/{sample_id}`
- `PATCH /api/samples/{sample_id}`
- `POST /api/qc-events`

The UI has page routes for sample actions, but those are not the same as stable API endpoints for CLI automation.

Recommendation:
- do **not** write a sample-status CLI yet,
- first add the sample API route with optimistic concurrency and audit logging,
- then add a small wrapper in this folder.
