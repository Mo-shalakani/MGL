"""
Initial schema for MarsGenLab (mdx schema)

- Creates schema, extensions, enums, core tables, triggers, and views.
- Mirrors MGL_database.sql, minus CREATE DATABASE. Uses IF EXISTS/IF NOT EXISTS
  where possible to reduce friction, but treat as a one-time migration.

Teaching note:
  We use raw SQL here because complex objects (enums, triggers, views) are often
  simpler and less error-prone to express in SQL. This keeps the migration close
  to the DBA’s mental model and is easier to review.
"""
from alembic import op


# revision identifiers, used by Alembic.
revision = "20251028_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
        -- Ensure schema and search path
        CREATE SCHEMA IF NOT EXISTS mdx;
        SET search_path = mdx, public;

        -- Recommended extensions (require appropriate privileges)
        -- Wrap in DO blocks to avoid failing migrations on limited privileges
        DO $$
        BEGIN
          EXECUTE 'CREATE EXTENSION IF NOT EXISTS citext';
        EXCEPTION WHEN insufficient_privilege THEN
          RAISE NOTICE 'Skipping citext: insufficient privileges';
        WHEN undefined_file THEN
          RAISE NOTICE 'Skipping citext: extension not available';
        END$$;

        DO $$
        BEGIN
          EXECUTE 'CREATE EXTENSION IF NOT EXISTS "uuid-ossp"';
        EXCEPTION WHEN insufficient_privilege THEN
          RAISE NOTICE 'Skipping uuid-ossp: insufficient privileges';
        WHEN undefined_file THEN
          RAISE NOTICE 'Skipping uuid-ossp: extension not available';
        END$$;

        -- Utility: updated_at trigger
        CREATE OR REPLACE FUNCTION mdx.set_updated_at() RETURNS trigger AS $$
        BEGIN
          NEW.updated_at := NOW();
          RETURN NEW;
        END;
        $$ LANGUAGE plpgsql;

        -- Enumerations
        DO $$
        BEGIN
          IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'sample_status') THEN
            CREATE TYPE sample_status AS ENUM ('queued','processing','complete','failed');
          END IF;

          IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'qc_role') THEN
            CREATE TYPE qc_role AS ENUM ('checker','approver');
          END IF;

          IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'overall_call') THEN
            CREATE TYPE overall_call AS ENUM ('pass','fail','inconclusive','not_applicable');
          END IF;

          IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'entity') THEN
            CREATE TYPE entity AS ENUM ('pool','run','panel','sample','user');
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
          qc_by_user_id  BIGINT REFERENCES mdx.users(id) ON DELETE SET NULL,
          qc_by_name     VARCHAR(200),
          qc_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
          notes          TEXT
        );
        CREATE INDEX IF NOT EXISTS qc_events_sample_idx ON mdx.qc_events(sample_id);
        CREATE INDEX IF NOT EXISTS qc_events_run_idx    ON mdx.qc_events(run_id);
        CREATE INDEX IF NOT EXISTS qc_events_role_idx   ON mdx.qc_events(role);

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
    )


def downgrade() -> None:
    op.execute(
        r"""
        SET search_path = mdx, public;

        -- Drop views first
        DROP VIEW IF EXISTS mdx.v_sample_detail;
        DROP VIEW IF EXISTS mdx.v_pool_samples;
        DROP VIEW IF EXISTS mdx.v_pool_summary;

        -- Drop triggers explicitly (table drops would drop them implicitly)
        DROP TRIGGER IF EXISTS trg_samples_updated_at ON mdx.samples;
        DROP TRIGGER IF EXISTS trg_users_updated_at ON mdx.users;

        -- Drop tables (reverse dependency order)
        DROP TABLE IF EXISTS mdx.audit_logs;
        DROP TABLE IF EXISTS mdx.panel_fail_reports;
        DROP TABLE IF EXISTS mdx.panel_top_genes;
        DROP TABLE IF EXISTS mdx.panel_caveats;
        DROP TABLE IF EXISTS mdx.qc_events;
        DROP TABLE IF EXISTS mdx.samples;
        DROP TABLE IF EXISTS mdx.runs;
        DROP TABLE IF EXISTS mdx.panels;
        DROP TABLE IF EXISTS mdx.password_resets;
        DROP TABLE IF EXISTS mdx.user_permissions;
        DROP TABLE IF EXISTS mdx.users;

        -- Drop helper function
        DROP FUNCTION IF EXISTS mdx.set_updated_at();

        -- Drop enums (types) last
        DROP TYPE IF EXISTS mdx.entity;
        DROP TYPE IF EXISTS mdx.overall_call;
        DROP TYPE IF EXISTS mdx.qc_role;
        DROP TYPE IF EXISTS mdx.sample_status;

        -- Optionally drop schema (commented out for safety)
        -- DROP SCHEMA IF EXISTS mdx;
        """
    )
