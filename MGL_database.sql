-- === Fresh MDx database & schema ===========================================
-- Run the CREATE DATABASE line once from a superuser connection (e.g. postgres);
-- then reconnect to the "mdx" DB to run the rest.

CREATE DATABASE mdx WITH ENCODING 'UTF8' TEMPLATE template1;

-- Reconnect to: \c mdx

CREATE SCHEMA IF NOT EXISTS mdx;
SET search_path = mdx, public;

-- Recommended extensions
CREATE EXTENSION IF NOT EXISTS citext;
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";

-- === Utility: updated_at trigger ===========================================
CREATE OR REPLACE FUNCTION mdx.set_updated_at() RETURNS trigger AS $$
BEGIN
  NEW.updated_at := NOW();
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- === Enumerations ==========================================================
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'sample_status') THEN
    CREATE TYPE sample_status AS ENUM ('queued','processing','complete','failed');
  END IF;

  -- Extend sample_status with 'imported' and 'error' if missing
  BEGIN
    EXECUTE 'ALTER TYPE sample_status ADD VALUE IF NOT EXISTS '|| quote_literal('imported');
  EXCEPTION WHEN undefined_object THEN
    -- For older PG without IF NOT EXISTS, try plain ADD and ignore duplicate
    BEGIN
      EXECUTE 'ALTER TYPE sample_status ADD VALUE '|| quote_literal('imported');
    EXCEPTION WHEN duplicate_object THEN NULL; END;
  END;
  BEGIN
    EXECUTE 'ALTER TYPE sample_status ADD VALUE IF NOT EXISTS '|| quote_literal('error');
  EXCEPTION WHEN undefined_object THEN
    BEGIN
      EXECUTE 'ALTER TYPE sample_status ADD VALUE '|| quote_literal('error');
    EXCEPTION WHEN duplicate_object THEN NULL; END;
  END;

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

-- === Users & Auth ==========================================================
CREATE TABLE IF NOT EXISTS users (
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
CREATE INDEX IF NOT EXISTS users_last_first_idx ON users(last_name, first_name);

DROP TRIGGER IF EXISTS trg_users_updated_at ON users;
CREATE TRIGGER trg_users_updated_at
BEFORE UPDATE ON users
FOR EACH ROW EXECUTE FUNCTION mdx.set_updated_at();

CREATE TABLE IF NOT EXISTS user_permissions (
  id               BIGSERIAL PRIMARY KEY,
  owner_user_id    BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  grantee_user_id  BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  UNIQUE (owner_user_id, grantee_user_id)
);
CREATE INDEX IF NOT EXISTS user_permissions_owner_idx   ON user_permissions(owner_user_id);
CREATE INDEX IF NOT EXISTS user_permissions_grantee_idx ON user_permissions(grantee_user_id);

CREATE TABLE IF NOT EXISTS password_resets (
  id             BIGSERIAL PRIMARY KEY,
  user_id        BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  requested_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  token          VARCHAR(100) NOT NULL UNIQUE,
  used_at        TIMESTAMPTZ,
  expires_at     TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS password_resets_user_idx   ON password_resets(user_id);
CREATE INDEX IF NOT EXISTS password_resets_active_idx ON password_resets(user_id, expires_at) WHERE used_at IS NULL;

-- === Core: Pools / Panels / Runs / Samples =================================
CREATE TABLE IF NOT EXISTS pools (
  id         BIGSERIAL PRIMARY KEY,
  pool_code  VARCHAR(50) UNIQUE NOT NULL,     -- previously ngs_pool_id
  name       VARCHAR(200),
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS pools_name_idx ON pools(name);

CREATE TABLE IF NOT EXISTS panels (
  id                    BIGSERIAL PRIMARY KEY,
  ngs_panel             VARCHAR(50),   -- widened from 10
  name                  VARCHAR(200),
  ngs_panel_full_name   VARCHAR(300),
  ngs_bed_file          VARCHAR(300),
  version               VARCHAR(20) NOT NULL DEFAULT '1.0'
);
CREATE INDEX IF NOT EXISTS panels_ngs_bed_idx ON panels(ngs_bed_file);
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_indexes WHERE indexname = 'panels_panel_version_uniq'
  ) THEN
    EXECUTE 'CREATE UNIQUE INDEX panels_panel_version_uniq ON panels(ngs_panel, version)';
  END IF;
END$$;

CREATE TABLE IF NOT EXISTS runs (
  id           BIGSERIAL PRIMARY KEY,
  run_name     VARCHAR(200) NOT NULL,
  set_up_date  TIMESTAMPTZ,
  pool_id      BIGINT REFERENCES pools(id) ON DELETE SET NULL,
  pipeline     VARCHAR(100),
  panel_id     BIGINT REFERENCES panels(id) ON DELETE SET NULL,
  analysed     BOOLEAN NOT NULL DEFAULT FALSE
);
CREATE UNIQUE INDEX IF NOT EXISTS runs_run_name_uniq ON runs(run_name);
CREATE INDEX IF NOT EXISTS runs_setup_idx  ON runs(set_up_date);
CREATE INDEX IF NOT EXISTS runs_panel_idx  ON runs(panel_id);
CREATE INDEX IF NOT EXISTS runs_pool_idx   ON runs(pool_id);

CREATE TABLE IF NOT EXISTS samples (
  id                    BIGSERIAL PRIMARY KEY,
  run_id                BIGINT REFERENCES runs(id)   ON DELETE CASCADE,
  pool_id               BIGINT REFERENCES pools(id)  ON DELETE SET NULL,
  molecular_sample_id   VARCHAR(50),
  ngs_sample_name       VARCHAR(100),
  sample_name_t         VARCHAR(100),
  sample_name_n         VARCHAR(100),
  tumour_type           VARCHAR(100),
  -- Teaching note: target_bed captures the target/assay label from samplesheets (e.g., RMH200Solid/Haemonc/WGS)
  target_bed            VARCHAR(100),
  tumour_content        NUMERIC(5,2),      -- 0..100 (%), adjust as needed
  coverage              NUMERIC(10,2) DEFAULT 0.85,
  min_freq              NUMERIC(6,4) DEFAULT 0.05,
  min_alt               INTEGER       DEFAULT 5,
  amp                   NUMERIC(10,3),
  del                   NUMERIC(10,3),
  status                sample_status NOT NULL DEFAULT 'queued',
  analysed              BOOLEAN NOT NULL DEFAULT FALSE,
  vpanel                VARCHAR(100),
  vpanel_id            BIGINT REFERENCES vpanels(id) ON DELETE SET NULL,
  metadata              JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at            TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at            TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
-- Track last external import details (germline importer)
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1
    FROM information_schema.columns
    WHERE table_schema = 'mdx' AND table_name = 'samples' AND column_name = 'last_import_trial_id'
  ) THEN
    ALTER TABLE samples ADD COLUMN last_import_trial_id BIGINT;
  END IF;
  IF NOT EXISTS (
    SELECT 1
    FROM information_schema.columns
    WHERE table_schema = 'mdx' AND table_name = 'samples' AND column_name = 'last_imported_at'
  ) THEN
    ALTER TABLE samples ADD COLUMN last_imported_at TIMESTAMPTZ;
  END IF;
  IF NOT EXISTS (
    SELECT 1
    FROM information_schema.columns
    WHERE table_schema = 'mdx' AND table_name = 'samples' AND column_name = 'last_import_status'
  ) THEN
    ALTER TABLE samples ADD COLUMN last_import_status VARCHAR(50);
  END IF;
  IF NOT EXISTS (
    SELECT 1
    FROM information_schema.columns
    WHERE table_schema = 'mdx' AND table_name = 'samples' AND column_name = 'last_import_external_run_id'
  ) THEN
    ALTER TABLE samples ADD COLUMN last_import_external_run_id VARCHAR(100);
  END IF;
END$$;
CREATE INDEX IF NOT EXISTS samples_run_idx        ON samples(run_id);
CREATE INDEX IF NOT EXISTS samples_pool_idx       ON samples(pool_id);
CREATE INDEX IF NOT EXISTS samples_molecular_idx  ON samples(molecular_sample_id);
CREATE INDEX IF NOT EXISTS samples_ngs_name_idx   ON samples(ngs_sample_name);
CREATE INDEX IF NOT EXISTS samples_metadata_gin   ON samples USING GIN (metadata);

DROP TRIGGER IF EXISTS trg_samples_updated_at ON samples;
CREATE TRIGGER trg_samples_updated_at
BEFORE UPDATE ON samples
FOR EACH ROW EXECUTE FUNCTION mdx.set_updated_at();

-- === QC / Governance =======================================================
CREATE TABLE IF NOT EXISTS qc_events (
  id             BIGSERIAL PRIMARY KEY,
  sample_id      BIGINT NOT NULL REFERENCES samples(id) ON DELETE CASCADE,
  run_id         BIGINT REFERENCES runs(id) ON DELETE SET NULL,
  role           qc_role NOT NULL,                 -- checker / approver
  qc_by_user_id  BIGINT REFERENCES users(id) ON DELETE SET NULL,
  qc_by_name     VARCHAR(200),
  qc_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  notes          TEXT
);
CREATE INDEX IF NOT EXISTS qc_events_sample_idx ON qc_events(sample_id);
CREATE INDEX IF NOT EXISTS qc_events_run_idx    ON qc_events(run_id);
CREATE INDEX IF NOT EXISTS qc_events_role_idx   ON qc_events(role);

CREATE TABLE IF NOT EXISTS panel_caveats (
  id         BIGSERIAL PRIMARY KEY,
  panel_id   BIGINT NOT NULL REFERENCES panels(id) ON DELETE CASCADE,
  caveat     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS panel_caveats_panel_idx ON panel_caveats(panel_id);

CREATE TABLE IF NOT EXISTS panel_top_genes (
  id         BIGSERIAL PRIMARY KEY,
  panel_id   BIGINT NOT NULL REFERENCES panels(id) ON DELETE CASCADE,
  gene       VARCHAR(100) NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS panel_top_genes_uniq ON panel_top_genes(panel_id, gene);

CREATE TABLE IF NOT EXISTS panel_fail_reports (
  id              BIGSERIAL PRIMARY KEY,
  panel_id        BIGINT NOT NULL REFERENCES panels(id) ON DELETE CASCADE,
  gene_result     VARCHAR(200),
  gene_report     VARCHAR(200),
  overall_result  overall_call,
  comments        VARCHAR(1000),
  created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS panel_fail_reports_panel_idx ON panel_fail_reports(panel_id);

-- Epic specimen source mapping (Epic ID -> PCGR code + description)
CREATE TABLE IF NOT EXISTS epic_specimen_source (
  specimen_source_id INTEGER PRIMARY KEY,
  specimen_source_description VARCHAR(300),
  pcgrcode VARCHAR(100)
);
CREATE INDEX IF NOT EXISTS epic_specimen_source_pcgr_idx ON epic_specimen_source(pcgrcode);

-- === Virtual Panels (vpanels) ==============================================
-- Teaching note:
-- - A "vpanel" is a named set of genes with an associated VAF threshold
--   that can be referenced by samples (samples.vpanel stores the code/name).
-- - We keep the gene list normalized in vpanel_genes for easy joins.
CREATE TABLE IF NOT EXISTS vpanels (
  id           BIGSERIAL PRIMARY KEY,
  name         VARCHAR(200),                  -- human-friendly name (without version suffix)
  version      VARCHAR(20) NOT NULL DEFAULT '1.0', -- semantic version like 1.0, 2.0
  panel_label  VARCHAR(100) NOT NULL,         -- pinned master panel label (e.g., RMH200Solidv3.0)
  panel_base   VARCHAR(50) NOT NULL,          -- canonical base (RMH200Solid|Haemonc)
  vaf          NUMERIC(6,4) NOT NULL DEFAULT 0.0500,  -- expressed as 0..1
  active       BOOLEAN NOT NULL DEFAULT TRUE,
  genes        TEXT[] NOT NULL DEFAULT '{}'::text[],  -- single array of genes per vpanel
  allowed_panels TEXT[] NOT NULL DEFAULT '{}'::text[], -- legacy compatibility: mirrors [panel_label]
  created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

DROP TRIGGER IF EXISTS trg_vpanels_updated_at ON vpanels;
CREATE TRIGGER trg_vpanels_updated_at
BEFORE UPDATE ON vpanels
FOR EACH ROW EXECUTE FUNCTION mdx.set_updated_at();

-- Ensure genes array is non-empty
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint WHERE conname = 'vpanels_genes_presence'
  ) THEN
    EXECUTE 'ALTER TABLE vpanels ADD CONSTRAINT vpanels_genes_presence CHECK (cardinality(genes) >= 1)';
  END IF;
  -- Drop legacy subset constraint; allowed_panels may now include versioned labels.
  IF EXISTS (
    SELECT 1 FROM pg_constraint WHERE conname = 'vpanels_allowed_subset'
  ) THEN
    EXECUTE 'ALTER TABLE vpanels DROP CONSTRAINT vpanels_allowed_subset';
  END IF;
END$$;

-- Ensure unique per virtual panel version + associated panel label
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_indexes WHERE indexname = 'vpanels_name_version_panel_label_uniq'
  ) THEN
    EXECUTE 'CREATE UNIQUE INDEX vpanels_name_version_panel_label_uniq ON vpanels(name, version, panel_label)';
  END IF;
END$$;

-- Deprecated normalized table (kept for legacy data migration if present)
-- Remove deprecated table if present (fresh schema installs won't have it)
DROP TABLE IF EXISTS vpanel_genes CASCADE;

-- Convenience view: one row per vpanel (genes already stored as array)
CREATE OR REPLACE VIEW vpanels_agg AS
SELECT
  v.id,
  v.name,
  v.version,
  v.panel_label,
  v.panel_base,
  v.vaf,
  v.active,
  v.allowed_panels,
  v.created_at,
  v.updated_at,
  v.genes
FROM vpanels v;

-- === Audit logs ============================================================
CREATE TABLE IF NOT EXISTS audit_logs (
  id            BIGSERIAL PRIMARY KEY,
  user_id       BIGINT REFERENCES users(id) ON DELETE SET NULL,
  entity_type   entity NOT NULL,
  entity_id     BIGINT NOT NULL,
  action        VARCHAR(50) NOT NULL,    -- create/update/delete
  details       JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS audit_logs_entity_idx ON audit_logs(entity_type, entity_id);

-- === Views to simplify the UI queries =====================================
CREATE OR REPLACE VIEW v_pool_summary AS
SELECT
  p.id,
  p.pool_code,
  p.name,
  COUNT(s.id)                      AS sample_count,
  MAX(r.set_up_date)               AS last_run_at
FROM pools p
LEFT JOIN runs r ON r.pool_id = p.id
LEFT JOIN samples s ON s.pool_id = p.id
GROUP BY p.id;

CREATE OR REPLACE VIEW v_pool_samples AS
SELECT
  p.id    AS pool_id,
  s.id    AS sample_id,
  s.molecular_sample_id,
  s.ngs_sample_name,
  s.sample_name_t,
  s.sample_name_n,
  s.status,
  s.tumour_type,
  s.target_bed,
  s.tumour_content,
  s.coverage,
  s.min_freq,
  s.min_alt,
  s.vpanel,
  s.vpanel_id,
  s.updated_at
FROM pools p
JOIN samples s ON s.pool_id = p.id;

CREATE OR REPLACE VIEW v_sample_detail AS
SELECT
  s.*, s.vpanel_id,
  r.run_name
FROM samples s
LEFT JOIN runs r ON r.id = s.run_id;

-- === Compatibility migrations =============================================
-- Teaching note:
-- - Alembic is the canonical path for evolving an existing database.
-- - This standalone SQL file is sometimes used manually, so keep lightweight
--   guarded upgrades here too. The guard avoids failing older databases where
--   InterOp tables have not been created by the app initializer yet.
DO $$
BEGIN
  IF to_regclass('mdx.interop_run_summary') IS NOT NULL THEN
    ALTER TABLE mdx.interop_run_summary
      ADD COLUMN IF NOT EXISTS reagent_kit VARCHAR(200);
  END IF;
END$$;

-- ===========================================================================
-- End of schema
