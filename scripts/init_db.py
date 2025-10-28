"""
Initialize and seed the MarsGenLab database without Alembic.

What this does
- Creates schema `mdx`, required extensions (best-effort), enums, tables, triggers, and views.
- Inserts an admin user and demo data (pool, panel, run, samples).

Usage
- Ensure your database exists (e.g., createdb mdx) and set DATABASE_URL in .env, e.g.:
  - postgresql:///mdx?host=/tmp  (local socket)
  - postgresql://user:pass@127.0.0.1:5432/mdx
- Run: python scripts/init_db.py

Teaching note:
- We intentionally avoid Alembic here to reduce moving parts. This script is idempotent
  and safe to re-run (uses IF NOT EXISTS / ON CONFLICT where possible).
"""
from __future__ import annotations

import os
from sqlalchemy import create_engine, text


def load_env() -> None:
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except Exception:
        pass


def normalize_db_url(url: str) -> str:
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url[len("postgresql://") :]
    return url


SCHEMA_SQL = r"""
-- Ensure schema and search path
CREATE SCHEMA IF NOT EXISTS mdx;
SET search_path = mdx, public;

-- Recommended extensions (best-effort)
DO $$
BEGIN
  BEGIN
    EXECUTE 'CREATE EXTENSION IF NOT EXISTS citext';
  EXCEPTION WHEN insufficient_privilege THEN
    RAISE NOTICE 'Skipping citext: insufficient privileges';
  WHEN undefined_file THEN
    RAISE NOTICE 'Skipping citext: extension not available';
  END;

  BEGIN
    EXECUTE 'CREATE EXTENSION IF NOT EXISTS "uuid-ossp"';
  EXCEPTION WHEN insufficient_privilege THEN
    RAISE NOTICE 'Skipping uuid-ossp: insufficient privileges';
  WHEN undefined_file THEN
    RAISE NOTICE 'Skipping uuid-ossp: extension not available';
  END;
END$$;

-- Utility: updated_at trigger
CREATE OR REPLACE FUNCTION mdx.set_updated_at() RETURNS trigger AS $$
BEGIN
  NEW.updated_at := NOW();
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- Enumerations (schema-qualified)
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace
                 WHERE t.typname = 'sample_status' AND n.nspname = 'mdx') THEN
    CREATE TYPE mdx.sample_status AS ENUM ('queued','processing','complete','failed');
  END IF;

  IF NOT EXISTS (SELECT 1 FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace
                 WHERE t.typname = 'qc_role' AND n.nspname = 'mdx') THEN
    CREATE TYPE mdx.qc_role AS ENUM ('checker','approver');
  END IF;

  IF NOT EXISTS (SELECT 1 FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace
                 WHERE t.typname = 'overall_call' AND n.nspname = 'mdx') THEN
    CREATE TYPE mdx.overall_call AS ENUM ('pass','fail','inconclusive','not_applicable');
  END IF;

  IF NOT EXISTS (SELECT 1 FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace
                 WHERE t.typname = 'entity' AND n.nspname = 'mdx') THEN
    CREATE TYPE mdx.entity AS ENUM ('pool','run','panel','sample','user');
  END IF;
END$$;

-- Users & Auth
CREATE TABLE IF NOT EXISTS mdx.users (
  id             BIGSERIAL PRIMARY KEY,
  email          CITEXT UNIQUE NOT NULL,
  first_name     VARCHAR(50),
  last_name      VARCHAR(50),
  phone          VARCHAR(50),
  is_anonymous   BOOLEAN NOT NULL DEFAULT FALSE,
  is_admin       BOOLEAN NOT NULL DEFAULT FALSE,
  password_hash  VARCHAR(255) NOT NULL,
  created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at     TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS users_last_first_idx ON mdx.users(last_name, first_name);

DROP TRIGGER IF EXISTS trg_users_updated_at ON mdx.users;
CREATE TRIGGER trg_users_updated_at
BEFORE UPDATE ON mdx.users
FOR EACH ROW EXECUTE FUNCTION mdx.set_updated_at();

CREATE TABLE IF NOT EXISTS mdx.user_permissions (
  id               BIGSERIAL PRIMARY KEY,
  owner_user_id    BIGINT NOT NULL REFERENCES mdx.users(id) ON DELETE CASCADE,
  grantee_user_id  BIGINT NOT NULL REFERENCES mdx.users(id) ON DELETE CASCADE,
  UNIQUE (owner_user_id, grantee_user_id)
);
CREATE INDEX IF NOT EXISTS user_permissions_owner_idx   ON mdx.user_permissions(owner_user_id);
CREATE INDEX IF NOT EXISTS user_permissions_grantee_idx ON mdx.user_permissions(grantee_user_id);

CREATE TABLE IF NOT EXISTS mdx.password_resets (
  id             BIGSERIAL PRIMARY KEY,
  user_id        BIGINT NOT NULL REFERENCES mdx.users(id) ON DELETE CASCADE,
  requested_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  token          VARCHAR(100) NOT NULL UNIQUE,
  used_at        TIMESTAMPTZ,
  expires_at     TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS password_resets_user_idx   ON mdx.password_resets(user_id);
CREATE INDEX IF NOT EXISTS password_resets_active_idx ON mdx.password_resets(user_id, expires_at) WHERE used_at IS NULL;

-- Core: Pools / Panels / Runs / Samples
CREATE TABLE IF NOT EXISTS mdx.pools (
  id         BIGSERIAL PRIMARY KEY,
  pool_code  VARCHAR(50) UNIQUE NOT NULL,
  name       VARCHAR(200),
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS pools_name_idx ON mdx.pools(name);

CREATE TABLE IF NOT EXISTS mdx.panels (
  id                    BIGSERIAL PRIMARY KEY,
  ngs_panel             VARCHAR(50) UNIQUE,
  name                  VARCHAR(200),
  ngs_panel_full_name   VARCHAR(300),
  ngs_bed_file          VARCHAR(300)
);
CREATE INDEX IF NOT EXISTS panels_ngs_bed_idx ON mdx.panels(ngs_bed_file);

CREATE TABLE IF NOT EXISTS mdx.runs (
  id           BIGSERIAL PRIMARY KEY,
  run_name     VARCHAR(200) NOT NULL,
  set_up_date  TIMESTAMPTZ,
  pool_id      BIGINT REFERENCES mdx.pools(id) ON DELETE SET NULL,
  pipeline     VARCHAR(100),
  panel_id     BIGINT REFERENCES mdx.panels(id) ON DELETE SET NULL,
  analysed     BOOLEAN NOT NULL DEFAULT FALSE
);
CREATE UNIQUE INDEX IF NOT EXISTS runs_run_name_uniq ON mdx.runs(run_name);
CREATE INDEX IF NOT EXISTS runs_setup_idx  ON mdx.runs(set_up_date);
CREATE INDEX IF NOT EXISTS runs_panel_idx  ON mdx.runs(panel_id);
CREATE INDEX IF NOT EXISTS runs_pool_idx   ON mdx.runs(pool_id);

CREATE TABLE IF NOT EXISTS mdx.samples (
  id                    BIGSERIAL PRIMARY KEY,
  run_id                BIGINT REFERENCES mdx.runs(id)   ON DELETE CASCADE,
  pool_id               BIGINT REFERENCES mdx.pools(id)  ON DELETE SET NULL,
  molecular_sample_id   VARCHAR(50),
  ngs_sample_name       VARCHAR(100),
  sample_name_t         VARCHAR(100),
  sample_name_n         VARCHAR(100),
  tumour_type           VARCHAR(100),
  tumour_content        NUMERIC(5,2),
  coverage              NUMERIC(10,2),
  min_freq              NUMERIC(6,4),
  min_alt               INTEGER,
  cnv_threshold         NUMERIC(6,3),
  amp                   NUMERIC(10,3),
  del                   NUMERIC(10,3),
  status                mdx.sample_status NOT NULL DEFAULT 'queued',
  analysed              BOOLEAN NOT NULL DEFAULT FALSE,
  trial_id              BIGINT,
  metadata              JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at            TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at            TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS samples_run_idx        ON mdx.samples(run_id);
CREATE INDEX IF NOT EXISTS samples_pool_idx       ON mdx.samples(pool_id);
CREATE INDEX IF NOT EXISTS samples_molecular_idx  ON mdx.samples(molecular_sample_id);
CREATE INDEX IF NOT EXISTS samples_ngs_name_idx   ON mdx.samples(ngs_sample_name);
CREATE INDEX IF NOT EXISTS samples_metadata_gin   ON mdx.samples USING GIN (metadata);

DROP TRIGGER IF EXISTS trg_samples_updated_at ON mdx.samples;
CREATE TRIGGER trg_samples_updated_at
BEFORE UPDATE ON mdx.samples
FOR EACH ROW EXECUTE FUNCTION mdx.set_updated_at();

-- QC / Governance
CREATE TABLE IF NOT EXISTS mdx.qc_events (
  id             BIGSERIAL PRIMARY KEY,
  sample_id      BIGINT NOT NULL REFERENCES mdx.samples(id) ON DELETE CASCADE,
  run_id         BIGINT REFERENCES mdx.runs(id) ON DELETE SET NULL,
  role           mdx.qc_role NOT NULL,
  qc_outcome     mdx.overall_call,
  qc_by_user_id  BIGINT REFERENCES mdx.users(id) ON DELETE SET NULL,
  qc_by_name     VARCHAR(200),
  qc_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  notes          TEXT
);
CREATE INDEX IF NOT EXISTS qc_events_sample_idx ON mdx.qc_events(sample_id);
CREATE INDEX IF NOT EXISTS qc_events_run_idx    ON mdx.qc_events(run_id);
CREATE INDEX IF NOT EXISTS qc_events_role_idx   ON mdx.qc_events(role);

-- In case table existed from a previous run without qc_outcome
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM information_schema.columns
    WHERE table_schema='mdx' AND table_name='qc_events' AND column_name='qc_outcome'
  ) THEN
    EXECUTE 'ALTER TABLE mdx.qc_events ADD COLUMN qc_outcome mdx.overall_call';
  END IF;
END$$;

CREATE TABLE IF NOT EXISTS mdx.panel_caveats (
  id         BIGSERIAL PRIMARY KEY,
  panel_id   BIGINT NOT NULL REFERENCES mdx.panels(id) ON DELETE CASCADE,
  caveat     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS panel_caveats_panel_idx ON mdx.panel_caveats(panel_id);

CREATE TABLE IF NOT EXISTS mdx.panel_top_genes (
  id         BIGSERIAL PRIMARY KEY,
  panel_id   BIGINT NOT NULL REFERENCES mdx.panels(id) ON DELETE CASCADE,
  gene       VARCHAR(100) NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS panel_top_genes_uniq ON mdx.panel_top_genes(panel_id, gene);

CREATE TABLE IF NOT EXISTS mdx.panel_fail_reports (
  id              BIGSERIAL PRIMARY KEY,
  panel_id        BIGINT NOT NULL REFERENCES mdx.panels(id) ON DELETE CASCADE,
  gene_result     VARCHAR(200),
  gene_report     VARCHAR(200),
  overall_result  mdx.overall_call,
  comments        VARCHAR(1000),
  created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS panel_fail_reports_panel_idx ON mdx.panel_fail_reports(panel_id);

-- Audit logs
CREATE TABLE IF NOT EXISTS mdx.audit_logs (
  id            BIGSERIAL PRIMARY KEY,
  user_id       BIGINT REFERENCES mdx.users(id) ON DELETE SET NULL,
  entity_type   mdx.entity NOT NULL,
  entity_id     BIGINT NOT NULL,
  action        VARCHAR(50) NOT NULL,
  details       JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS audit_logs_entity_idx ON mdx.audit_logs(entity_type, entity_id);

-- Views
CREATE OR REPLACE VIEW mdx.v_pool_summary AS
SELECT
  p.id,
  p.pool_code,
  p.name,
  COUNT(s.id)                      AS sample_count,
  MAX(r.set_up_date)               AS last_run_at
FROM mdx.pools p
LEFT JOIN mdx.runs r ON r.pool_id = p.id
LEFT JOIN mdx.samples s ON s.pool_id = p.id
GROUP BY p.id;

CREATE OR REPLACE VIEW mdx.v_pool_samples AS
SELECT
  p.id    AS pool_id,
  s.id    AS sample_id,
  s.molecular_sample_id,
  s.ngs_sample_name,
  s.sample_name_t,
  s.sample_name_n,
  s.status,
  s.tumour_type,
  s.tumour_content,
  s.coverage,
  s.updated_at
FROM mdx.pools p
JOIN mdx.samples s ON s.pool_id = p.id;

CREATE OR REPLACE VIEW mdx.v_sample_detail AS
SELECT
  s.*,
  r.run_name,
  r.set_up_date,
  pn.name      AS panel_name,
  pn.ngs_panel AS panel_short
FROM mdx.samples s
LEFT JOIN mdx.runs   r  ON r.id  = s.run_id
LEFT JOIN mdx.panels pn ON pn.id = r.panel_id;
"""


def hash_password(plaintext: str) -> str:
    from argon2 import PasswordHasher
    return PasswordHasher().hash(plaintext)


def main() -> None:
    load_env()
    db_url = os.getenv("DATABASE_URL", "postgresql:///mdx?host=/tmp")
    engine = create_engine(
        normalize_db_url(db_url),
        connect_args={"options": "-c search_path=mdx,public"},
        pool_pre_ping=True,
    )

    print("Connecting to:", db_url)
    with engine.begin() as conn:
        # Hard reset: drop and recreate the mdx schema to avoid duplicates
        # Teaching note: This is destructive for the mdx schema; keep data elsewhere if needed.
        conn.exec_driver_sql("DROP SCHEMA IF EXISTS mdx CASCADE;")
        # Create schema and core objects
        conn.exec_driver_sql(SCHEMA_SQL)

        # Seed admin and demo data
        admin_email = os.getenv("SEED_ADMIN_EMAIL", "admin@example.com")
        admin_password = os.getenv("SEED_ADMIN_PASSWORD", "admin123")

        conn.execute(
            text(
                """
                INSERT INTO mdx.users (email, first_name, last_name, is_admin, password_hash)
                VALUES (:email, 'Admin', 'User', TRUE, :ph)
                ON CONFLICT (email) DO NOTHING
                """
            ),
            {"email": admin_email, "ph": hash_password(admin_password)},
        )

        panel_id = conn.execute(
            text(
                """
                INSERT INTO mdx.panels (ngs_panel, name, ngs_panel_full_name, ngs_bed_file)
                VALUES ('PANEL01', 'Demo Panel', 'Demo Panel Full Name', '/path/to/demo.bed')
                ON CONFLICT (ngs_panel) DO NOTHING
                RETURNING id
                """
            )
        ).scalar()
        if panel_id is None:
            panel_id = conn.execute(text("SELECT id FROM mdx.panels WHERE ngs_panel = 'PANEL01'"))
            panel_id = panel_id.scalar_one()

        pool_id = conn.execute(
            text(
                """
                INSERT INTO mdx.pools (pool_code, name)
                VALUES ('POOL001', 'Demo Pool')
                ON CONFLICT (pool_code) DO NOTHING
                RETURNING id
                """
            )
        ).scalar()
        if pool_id is None:
            pool_id = conn.execute(text("SELECT id FROM mdx.pools WHERE pool_code = 'POOL001'"))
            pool_id = pool_id.scalar_one()

        run_id = conn.execute(
            text(
                """
                INSERT INTO mdx.runs (run_name, set_up_date, pool_id, pipeline, panel_id, analysed)
                VALUES ('RUN001', NOW(), :pool_id, 'demo', :panel_id, TRUE)
                ON CONFLICT (run_name) DO NOTHING
                RETURNING id
                """
            ),
            {"pool_id": pool_id, "panel_id": panel_id},
        ).scalar()
        if run_id is None:
            run_id = conn.execute(text("SELECT id FROM mdx.runs WHERE run_name = 'RUN001'"))
            run_id = run_id.scalar_one()

        conn.execute(
            text(
                """
                INSERT INTO mdx.samples (
                    run_id, pool_id, molecular_sample_id, ngs_sample_name, sample_name_t,
                    tumour_type, tumour_content, coverage, status, analysed, metadata
                ) VALUES
                (:run_id, :pool_id, 'MS-0001', 'NGS-0001', 'SAMPLE-T-1', 'Lung', 45.0, 320.5, 'processing', TRUE, '{}'::jsonb)
                ON CONFLICT DO NOTHING
                """
            ),
            {"run_id": run_id, "pool_id": pool_id},
        )
        conn.execute(
            text(
                """
                INSERT INTO mdx.samples (
                    run_id, pool_id, molecular_sample_id, ngs_sample_name, sample_name_t,
                    tumour_type, tumour_content, coverage, status, analysed, metadata
                ) VALUES
                (:run_id, :pool_id, 'MS-0002', 'NGS-0002', 'SAMPLE-T-2', 'Breast', 30.0, 290.0, 'complete', TRUE, '{}'::jsonb)
                ON CONFLICT DO NOTHING
                """
            ),
            {"run_id": run_id, "pool_id": pool_id},
        )

        # Additional demo pool/run and expanded sample set
        pool2_id = conn.execute(
            text(
                """
                INSERT INTO mdx.pools (pool_code, name)
                VALUES ('POOL002', 'Secondary Pool')
                ON CONFLICT (pool_code) DO NOTHING
                RETURNING id
                """
            )
        ).scalar()
        if pool2_id is None:
            pool2_id = conn.execute(text("SELECT id FROM mdx.pools WHERE pool_code = 'POOL002'"))
            pool2_id = pool2_id.scalar_one()

        run2_id = conn.execute(
            text(
                """
                INSERT INTO mdx.runs (run_name, set_up_date, pool_id, pipeline, panel_id, analysed)
                VALUES ('RUN002', NOW(), :pool_id, 'demo', :panel_id, TRUE)
                ON CONFLICT (run_name) DO NOTHING
                RETURNING id
                """
            ),
            {"pool_id": pool2_id, "panel_id": panel_id},
        ).scalar()
        if run2_id is None:
            run2_id = conn.execute(text("SELECT id FROM mdx.runs WHERE run_name = 'RUN002'"))
            run2_id = run2_id.scalar_one()

        # Generate multiple samples with varied coverage (below/above 290)
        def make_sample_vals(idx: int, run: int, pool: int):
            cov = 260 + (idx * 15) % 100  # cycles through 260..359 to include <290 and >290
            tcnt = 20 + (idx * 7) % 60
            return {
                "run_id": run,
                "pool_id": pool,
                "msid": f"MS-{1000+idx}",
                "ngs": f"NGS-{1000+idx}",
                "name_t": f"SAMPLE-T-{idx}",
                "ttype": "Demo",
                "tcontent": float(tcnt),
                "coverage": float(cov),
                "status": "processing" if idx % 3 else "complete",
            }

        for i in range(1, 16):
            vals = make_sample_vals(i, run_id, pool_id)
            conn.execute(
                text(
                    """
                    INSERT INTO mdx.samples (
                      run_id, pool_id, molecular_sample_id, ngs_sample_name, sample_name_t,
                      tumour_type, tumour_content, coverage, status, analysed, metadata
                    ) VALUES (
                      :run_id, :pool_id, :msid, :ngs, :name_t, :ttype, :tcontent, :coverage, :status, TRUE, '{}'::jsonb
                    )
                    ON CONFLICT DO NOTHING
                    """
                ),
                vals,
            )

        for i in range(16, 31):
            vals = make_sample_vals(i, run2_id, pool2_id)
            conn.execute(
                text(
                    """
                    INSERT INTO mdx.samples (
                      run_id, pool_id, molecular_sample_id, ngs_sample_name, sample_name_t,
                      tumour_type, tumour_content, coverage, status, analysed, metadata
                    ) VALUES (
                      :run_id, :pool_id, :msid, :ngs, :name_t, :ttype, :tcontent, :coverage, :status, TRUE, '{}'::jsonb
                    )
                    ON CONFLICT DO NOTHING
                    """
                ),
                vals,
            )

        # Ensure every sample gets a default QC at import:
        # - coverage < 290 => 'inconclusive' (displayed as QUERY in UI)
        # - otherwise => 'pass'
        conn.execute(
            text(
                """
                INSERT INTO mdx.qc_events (sample_id, run_id, role, qc_outcome, qc_by_name, notes)
                SELECT s.id, s.run_id, 'checker',
                       CASE WHEN s.coverage IS NOT NULL AND s.coverage < 290
                            THEN CAST('inconclusive' AS mdx.overall_call)
                            ELSE CAST('pass' AS mdx.overall_call)
                       END,
                       'system', 'auto import QC'
                FROM mdx.samples s
                WHERE NOT EXISTS (
                  SELECT 1 FROM mdx.qc_events qe WHERE qe.sample_id = s.id
                )
                """
            )
        )

    print("Database initialized and demo data seeded.")
    print("Admin:", os.getenv("SEED_ADMIN_EMAIL", "admin@example.com"), "Password:", os.getenv("SEED_ADMIN_PASSWORD", "admin123"))


if __name__ == "__main__":
    main()
