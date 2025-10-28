MarsGenLab — Scaffold and Migrations

Overview
- Purpose: Provide an initial, modern FastAPI + PostgreSQL scaffold, with Alembic migrations that implement the provided MarsGenLab schema (mdx schema).
- Scope here: Project structure, Alembic setup, and a single initial migration derived from MGL_database.sql. No functional API routes yet.

Quick Start (no Alembic)
- Create a Postgres database and ensure you can connect (e.g., `createdb mdx`).
- Copy `.env.example` to `.env` and set `DATABASE_URL`.
  - Local socket: `postgresql:///mdx?host=/tmp`
  - TCP: `postgresql://user:pass@127.0.0.1:5432/mdx`
- Install dependencies: `pip install -r requirements.txt`
- Initialize and seed DB: `python scripts/init_db.py`
  - WARNING: This resets the `mdx` schema (DROP SCHEMA ... CASCADE) on every run.
  - Recreates schema/tables/views and seeds admin + demo data

Run the app
- Set env (example):
  - `export DATABASE_URL=postgresql:///mdx?host=/tmp`
  - `export SECRET_KEY=dev-change-me`
- Start server: `uvicorn app.main:app --reload`
- Visit: http://localhost:8000/login (use the seeded admin credentials)

Troubleshooting
- Error: `FATAL: role "USER" does not exist` → Your `DATABASE_URL` still contains a placeholder. Replace `USER`/`PASSWORD` with your actual Postgres username and password.
- Error creating extensions (citext/uuid-ossp): The initializer will skip these if privileges are missing; you can install them later with a superuser.
- Can’t connect: Verify host, port, and that the database `mdx` exists: `createdb mdx` (use a role that has permission or a superuser).

Inspect with psql
- Use a psql-friendly URL (no SQLAlchemy driver suffix), e.g.: `export PSQL_URL=postgresql://postgres:postgres@127.0.0.1:5432/mdx`
- List schemas and tables:
  - `psql "$PSQL_URL" -c "\dn+"`
  - `psql "$PSQL_URL" -c "\dt mdx.*"`
- Note: If you use the initializer, there is no Alembic version table — that’s expected.

Configuration
- Database URL: Set `DATABASE_URL` (e.g., `postgresql+psycopg://user:pass@localhost:5432/mdx`).
- Search path: Migrations set `search_path` to `mdx, public` so objects land in the `mdx` schema.
- Extensions: `citext` and `uuid-ossp` are created if they don't already exist (requires privileges).

Contents
- `scripts/init_db.py`: One-shot initializer and seeder (use this, skip Alembic).
- `alembic/`: Legacy migration files (ignore if using init_db.py).
- `docs/DEVELOPER_NOTES.md`: Notes explaining decisions and best practices for junior devs.
- `MGL_database.sql`: Original SQL for reference (not executed directly by the app).

Next Steps (suggested)
- Add application scaffolding (`app/`) with DB engine, auth/session middleware, and initial routers.
- Map core ORM models with `schema='mdx'` or set `search_path` on connect.
- Implement the initial vertical slice: login, `/` pools list (from `v_pool_summary`).
