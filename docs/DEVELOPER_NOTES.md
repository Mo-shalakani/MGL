MarsGenLab — Developer Notes (Scaffold)

Goals
- Keep database objects in a separate `mdx` schema.
- Manage schema bootstrap via `scripts/init_db.py` (idempotent) and forward data/schema changes via Alembic revisions.
- Prefer optimistic concurrency on mutable entities (`samples.updated_at`).
- Centralize observability/audit via `audit_logs`.

Search Path Strategy
- Initialize schema with `scripts/init_db.py`, which sets `SET search_path TO mdx, public;`.
- Application code can either:
  - Set `__table_args__ = {"schema": "mdx"}` on ORM models, or
  - Set `search_path` per-connection (current approach; recommended for mixed raw SQL + ORM).

Enums
- Database enums: `sample_status`, `qc_role`, `overall_call`, `entity` are created in `mdx`.
- Mirror these in Pydantic/SQLAlchemy enums for validation and safer updates.

Optimistic Concurrency (Samples)
- Update statement must include the previous `updated_at` value in the WHERE clause.
- If `rowcount == 0`, return 409 (refresh and retry). The DB trigger updates `updated_at`.

Audit Logging
- For each mutation, insert a row into `audit_logs` within the same transaction.
- Store `entity_type`, `entity_id`, `action` (create/update/delete), and a compact diff in `details` JSON.

Views Usage
- Expose read operations via existing views:
  - `v_pool_summary` for landing page
  - `v_pool_samples` for pool detail (with pagination)
  - `v_sample_detail` for sample detail
- Treat views as read-only in code. Use text queries or map them as read-only ORM models.

Security Baseline
- Require auth on all routes except `/login`.
- Sessions via signed, server-side cookies.
- CSRF protection for POST/PATCH/DELETE; include HTMX header compatibility.
- Password hashing: argon2 (preferred) or bcrypt; never store plaintext.

Schema Changes
- Use `scripts/init_db.py` for fresh/bootstrap setup and destructive local resets.
- Use Alembic for forward changes in ordered revisions:
  - `alembic/versions/20260303_0001_baseline.py` = baseline stamp for restored DBs.
  - `alembic/versions/20260303_0002_sync_vpanels_from_csv.py` = safe `vpanels` sync workflow.
- Keep SQL objects schema-qualified under `mdx`.
