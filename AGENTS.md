Agent instructions - imagine you are a developer trying to teach a junior dev about web development. As such, leave well documented code and demonstrations of core-concepts and best practice in notes.  

Project: MarsGenLab - a web interface for bioinformatics workflow automation, sample QC checking & sample report generation.
Stack: Python (FastAPI), PostgreSQL, SQLAlchemy 2.x, Alembic, Jinja2 (+HTMX optional)

1) Core domain model (DB-backed)

pools: top-level landing list. Key fields: pool_code, name.

runs: sequencing runs; linked to pools and panels.

panels: assay/panel metadata; includes BED file path fields.

samples: belong to a run and (redundantly for convenience) a pool.
Editable on the Sample page: status (enum), selected numeric fields, and metadata (JSONB).

qc_events: normalized record of checking/approval actions (role = checker|approver).

panel_ tables*: caveats, top genes, and fail-report metadata.

users / user_permissions / password_resets: auth + permissions.

audit_logs: store who changed what (entity_type, entity_id, action, details JSON).

2) Pages & canonical queries

Login: email + password. Store session; use server-side cookies.

Landing (Pools): SELECT * FROM v_pool_summary ORDER BY pool_code;

Pool Detail (Samples list):
SELECT * FROM v_pool_samples WHERE pool_id = :pool_id ORDER BY updated_at DESC LIMIT :limit OFFSET :offset;

Sample Page (Detail):
SELECT * FROM v_sample_detail WHERE id = :sample_id;

3) Mutations (Sample page)

PATCH /samples/{id}
Input: { status?, metadata?, numeric fields?, updated_at }
Server must check optimistic concurrency:
UPDATE samples SET ... , updated_at=NOW() WHERE id=:id AND updated_at=:updated_at_old;
If rowcount = 0 → return 409 Conflict (“refresh and retry”).
Always append an audit_logs entry within the same transaction.

4) Roles & security (minimum)

Roles inferred from users.is_admin; granular sharing via user_permissions if needed.

Require auth on all routes except /login.

CSRF for POST/PATCH/DELETE.

Passwords stored as argon2 or bcrypt hashes in users.password_hash.

5) API surface (suggested)

GET /api/pools → list (query: q, pagination)

GET /api/pools/{pool_id}

GET /api/samples?pool_id=...

GET /api/samples/{sample_id}

PATCH /api/samples/{sample_id} → partial update (validates enum transitions; concurrency check)

POST /api/qc-events → record checker/approver action (links sample_id, role, qc_by_user_id/qc_by_name, notes)

6) Conventions

Time: use TIMESTAMPTZ; client sends/receives ISO-8601 in UTC.

IDs: DB uses BIGSERIAL; API can expose them as strings.

Enums: sample_status, qc_role, overall_call (mirror in Pydantic).

Free-form fields: sample metadata is JSONB; keep bounded schema in UI forms.

Observability: log user id, route, entity, and diff-like details JSON in audit_logs.

