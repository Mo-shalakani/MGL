MarsGenLab — Scaffold and Migrations

Overview
- Purpose: Provide an initial, modern FastAPI + PostgreSQL scaffold, with Alembic migrations that implement the provided MarsGenLab schema (mdx schema).
- Scope here: Project structure, Alembic setup, and a single initial migration derived from MGL_database.sql. No functional API routes yet.

Quick Start
- Create a Postgres database (outside Alembic) and ensure you can connect.
- Copy `.env.example` to `.env` and adjust `DATABASE_URL`.
- Run Alembic migrations to create the schema:
  - `alembic upgrade head`

Seed demo data (admin + sample content)
- Install dependencies: `pip install -r requirements.txt`
- Seed: `python scripts/seed_demo.py`
  - Creates admin `admin@example.com` with password `admin123`
  - Inserts a demo pool, panel, run, and two samples

Run the app
- Set env (example):
  - `export DATABASE_URL=postgresql+psycopg://postgres:postgres@localhost:5432/mdx`
  - `export SECRET_KEY=dev-change-me`
- Start server: `uvicorn app.main:app --reload`
- Visit: http://localhost:8000/login (use the seeded admin credentials)

Configuration
- Database URL: Set `DATABASE_URL` (e.g., `postgresql+psycopg://user:pass@localhost:5432/mdx`).
- Search path: Migrations set `search_path` to `mdx, public` so objects land in the `mdx` schema.
- Extensions: `citext` and `uuid-ossp` are created if they don't already exist (requires privileges).

Contents
- `alembic/`: Alembic environment and initial migration.
- `docs/DEVELOPER_NOTES.md`: Notes explaining decisions and best practices for junior devs.
- `MGL_database.sql`: Original SQL for reference (not executed directly by the app).
- `scripts/seed_demo.py`: Seeds an admin user and demo data for quick UI verification.

Next Steps (suggested)
- Add application scaffolding (`app/`) with DB engine, auth/session middleware, and initial routers.
- Map core ORM models with `schema='mdx'` or set `search_path` on connect.
- Implement the initial vertical slice: login, `/` pools list (from `v_pool_summary`).
