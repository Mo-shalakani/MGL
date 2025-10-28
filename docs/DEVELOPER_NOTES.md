MarsGenLab — Developer Notes (Scaffold)

Goals
- Keep database objects in a separate `mdx` schema.
- Use Alembic to manage schema (enums, triggers, views included).
- Prefer optimistic concurrency on mutable entities (`samples.updated_at`).
- Centralize observability/audit via `audit_logs`.

Search Path Strategy
- Migrations set `SET search_path TO mdx, public;` to place objects into `mdx`.
- Application code can either:
  - Set `__table_args__ = {"schema": "mdx"}` on ORM models, or
  - Set `search_path` per-connection (recommended for mixed raw SQL + ORM).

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

Security Baseline (to add in app code)
- Require auth on all routes except `/login`.
- Sessions via signed, server-side cookies.
- CSRF protection for POST/PATCH/DELETE; include HTMX header compatibility.
- Password hashing: argon2 (preferred) or bcrypt; never store plaintext.

Alembic Tips
- Avoid `CREATE DATABASE` in migrations. Create DB outside and point `DATABASE_URL` at it.
- Place the Alembic version table in the `mdx` schema for clarity (`version_table_schema='mdx'`).
- Use raw SQL inside migrations for complex objects (enums, triggers, views), keeping downgrades reversible.

