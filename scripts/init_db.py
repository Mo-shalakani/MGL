"""
Initialize and seed the MarsGenLab database.

What this does
- Creates schema `mdx`, required extensions (best-effort), enums, tables, triggers, and views.
- Inserts an admin user and demo data (pool, panel, run, samples).

Usage
- Ensure your database exists (e.g., createdb mdx) and set DATABASE_URL in .env, e.g.:
  - postgresql:///mdx?host=/tmp  (local socket)
  - postgresql://user:pass@127.0.0.1:5432/mdx
- Run: python scripts/init_db.py

Teaching note:
- We intentionally avoid a migrations tool here to reduce moving parts. This script is idempotent
  and safe to re-run (uses IF NOT EXISTS / ON CONFLICT where possible).
"""
from __future__ import annotations

import os
from sqlalchemy import create_engine, text
import argparse
import sys
from pathlib import Path


def load_env() -> None:
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except Exception:
        pass


# Ensure project root is importable when running as a script (python scripts/init_db.py)
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    from app.config import normalize_db_url
    from app.services.sample_classification import is_technical_sample
except Exception:
    # Fallback: local implementation if app package isn't importable
    def normalize_db_url(url: str) -> str:
        if url.startswith("postgresql://"):
            return "postgresql+psycopg://" + url[len("postgresql://") :]
        return url

    def is_technical_sample(sample_ids=None, *, vpanel: str | None = None) -> bool:
        # Keep script functional in constrained environments where app imports fail.
        if sample_ids is None:
            return False
        if isinstance(sample_ids, str):
            values = [sample_ids]
        else:
            values = list(sample_ids)
        for s in values:
            txt = (s or "").upper()
            if "-25LM-" in txt or "-25S" in txt:
                return True
        return False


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

  IF NOT EXISTS (SELECT 1 FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace
                 WHERE t.typname = 'pool_status' AND n.nspname = 'mdx') THEN
    CREATE TYPE mdx.pool_status AS ENUM ('sequencing','pipeline','completed','failed','processed');
  END IF;
END$$;

-- Ensure 'processed' is present in mdx.pool_status for existing deployments
DO $$
DECLARE exists_val BOOLEAN;
BEGIN
  SELECT EXISTS (
    SELECT 1
    FROM pg_type t
    JOIN pg_namespace ns ON ns.oid = t.typnamespace
    JOIN pg_enum e ON e.enumtypid = t.oid
    WHERE ns.nspname = 'mdx' AND t.typname = 'pool_status' AND e.enumlabel = 'processed'
  ) INTO exists_val;
  IF NOT exists_val THEN
    EXECUTE 'ALTER TYPE mdx.pool_status ADD VALUE ''processed''';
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
  status     mdx.pool_status NOT NULL DEFAULT 'sequencing',
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS pools_name_idx ON mdx.pools(name);

-- Add run_folder_id (denormalized reference to canonical run folder for the pool)
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM information_schema.columns
    WHERE table_schema='mdx' AND table_name='pools' AND column_name='run_folder_id'
  ) THEN
    EXECUTE 'ALTER TABLE mdx.pools ADD COLUMN run_folder_id VARCHAR(200)';
  END IF;
END$$;
CREATE INDEX IF NOT EXISTS pools_run_folder_idx ON mdx.pools(run_folder_id);

-- Backfill: add status column to existing pools table if missing
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM information_schema.columns
    WHERE table_schema='mdx' AND table_name='pools' AND column_name='status'
  ) THEN
    EXECUTE 'ALTER TABLE mdx.pools ADD COLUMN status mdx.pool_status NOT NULL DEFAULT ''sequencing''';
  END IF;
END$$;

-- Add pipeline label on pools (e.g., Somatic/cfDNA/RNA/Mixed)
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM information_schema.columns
    WHERE table_schema='mdx' AND table_name='pools' AND column_name='pipeline'
  ) THEN
    EXECUTE 'ALTER TABLE mdx.pools ADD COLUMN pipeline VARCHAR(100)';
  END IF;
END$$;

-- Add MultiQC submission timestamp to avoid duplicate submissions across workers
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM information_schema.columns
    WHERE table_schema='mdx' AND table_name='pools' AND column_name='multiqc_submitted_at'
  ) THEN
    EXECUTE 'ALTER TABLE mdx.pools ADD COLUMN multiqc_submitted_at TIMESTAMPTZ';
  END IF;
END$$;

CREATE TABLE IF NOT EXISTS mdx.panels (
  id                    BIGSERIAL PRIMARY KEY,
  ngs_panel             VARCHAR(50),
  name                  VARCHAR(200),
  ngs_panel_full_name   VARCHAR(300),
  ngs_bed_file          VARCHAR(300),
  version               VARCHAR(20) NOT NULL DEFAULT '1.0'
);
CREATE INDEX IF NOT EXISTS panels_ngs_bed_idx ON mdx.panels(ngs_bed_file);

-- Ensure version column and unique (ngs_panel, version)
DO $$
DECLARE ctext text;
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM information_schema.columns
    WHERE table_schema='mdx' AND table_name='panels' AND column_name='version'
  ) THEN
    EXECUTE 'ALTER TABLE mdx.panels ADD COLUMN version VARCHAR(20) NOT NULL DEFAULT ''1.0''';
  END IF;
  -- Drop any unique constraint solely on ngs_panel
  FOR ctext IN
    SELECT conname FROM pg_constraint c
    JOIN pg_class t ON t.oid=c.conrelid
    JOIN pg_namespace n ON n.oid=t.relnamespace
    WHERE n.nspname='mdx' AND t.relname='panels' AND c.contype='u'
  LOOP
    BEGIN
      -- Avoid server-side format() to prevent client placeholder scanning; use quote_ident
      EXECUTE 'ALTER TABLE mdx.panels DROP CONSTRAINT ' || quote_ident(ctext);
    EXCEPTION WHEN undefined_object THEN
      CONTINUE;
    END;
  END LOOP;
  -- Create unique index on (ngs_panel, version)
  IF NOT EXISTS (
    SELECT 1 FROM pg_indexes WHERE schemaname='mdx' AND indexname='panels_panel_version_uniq'
  ) THEN
    EXECUTE 'CREATE UNIQUE INDEX panels_panel_version_uniq ON mdx.panels(ngs_panel, version)';
  END IF;
END$$;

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

-- Pool ID counters (per-year sequential suffix for Pool_<YYYY><NNNN>)
CREATE TABLE IF NOT EXISTS mdx.pool_counters (
  year        INTEGER PRIMARY KEY,
  last_suffix INTEGER NOT NULL DEFAULT 0
);
-- Backfill counters based on existing pools (idempotent, keeps the max)
INSERT INTO mdx.pool_counters(year, last_suffix)
SELECT CAST(SUBSTRING(pool_code FROM 6 FOR 4) AS int) AS y,
       MAX(CAST(RIGHT(pool_code, 4) AS int))       AS last_suffix
FROM mdx.pools
WHERE pool_code ~ '^Pool_[0-9]{8}$'
GROUP BY 1
ON CONFLICT (year) DO UPDATE
SET last_suffix = GREATEST(mdx.pool_counters.last_suffix, EXCLUDED.last_suffix);

CREATE TABLE IF NOT EXISTS mdx.samples (
  id                    BIGSERIAL PRIMARY KEY,
  run_id                BIGINT REFERENCES mdx.runs(id)   ON DELETE CASCADE,
  pool_id               BIGINT REFERENCES mdx.pools(id)  ON DELETE SET NULL,
  molecular_sample_id   VARCHAR(50),
  ngs_sample_name       VARCHAR(100),
  sample_name_t         VARCHAR(100),
  sample_name_n         VARCHAR(100),
  tumour_type           VARCHAR(100),
  -- target_bed: target/assay label from samplesheets (e.g., RMH200Solid/Haemonc/WGS)
  target_bed            VARCHAR(100),
  tumour_content        NUMERIC(5,2),
  coverage              NUMERIC(10,2) DEFAULT 0.85,
  min_freq              NUMERIC(6,4) DEFAULT 0.05,
  min_alt               INTEGER       DEFAULT 5,
  amp                   NUMERIC(10,3),
  del                   NUMERIC(10,3),
  external              BOOLEAN NOT NULL DEFAULT FALSE,
  status                mdx.sample_status NOT NULL DEFAULT 'queued',
  analysed              BOOLEAN NOT NULL DEFAULT FALSE,
  vpanel                VARCHAR(100),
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

-- Backfill: add 'external' column to samples if missing
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM information_schema.columns
    WHERE table_schema='mdx' AND table_name='samples' AND column_name='external'
  ) THEN
    EXECUTE 'ALTER TABLE mdx.samples ADD COLUMN external BOOLEAN NOT NULL DEFAULT FALSE';
  END IF;
END$$;

-- Backfill: add 'completed_at' timestamp to samples for watcher
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM information_schema.columns
    WHERE table_schema='mdx' AND table_name='samples' AND column_name='completed_at'
  ) THEN
    EXECUTE 'ALTER TABLE mdx.samples ADD COLUMN completed_at TIMESTAMPTZ';
  END IF;
END$$;

-- Helpful index for watcher queries
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_indexes WHERE schemaname='mdx' AND indexname='samples_status_idx'
  ) THEN
    EXECUTE 'CREATE INDEX samples_status_idx ON mdx.samples(status)';
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_indexes WHERE schemaname='mdx' AND indexname='samples_pool_status_idx'
  ) THEN
    EXECUTE 'CREATE INDEX samples_pool_status_idx ON mdx.samples(pool_id, status)';
  END IF;
END$$;

-- Backfill: add 'target_bed' to samples if missing
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM information_schema.columns
    WHERE table_schema='mdx' AND table_name='samples' AND column_name='target_bed'
  ) THEN
    EXECUTE 'ALTER TABLE mdx.samples ADD COLUMN target_bed VARCHAR(100)';
  END IF;
END$$;

-- Apply column default/backfill for existing deployments and drop deprecated column
DO $$
BEGIN
  -- Drop cnv_threshold if it exists
  IF EXISTS (
    SELECT 1 FROM information_schema.columns
    WHERE table_schema='mdx' AND table_name='samples' AND column_name='cnv_threshold'
  ) THEN
    EXECUTE 'ALTER TABLE mdx.samples DROP COLUMN cnv_threshold';
  END IF;

  -- Set defaults if not set and backfill NULLs
  IF EXISTS (
    SELECT 1 FROM information_schema.columns
    WHERE table_schema='mdx' AND table_name='samples' AND column_name='coverage'
  ) THEN
    EXECUTE 'ALTER TABLE mdx.samples ALTER COLUMN coverage SET DEFAULT 0.85';
    EXECUTE 'UPDATE mdx.samples SET coverage = 0.85 WHERE coverage IS NULL';
  END IF;
  IF EXISTS (
    SELECT 1 FROM information_schema.columns
    WHERE table_schema='mdx' AND table_name='samples' AND column_name='min_freq'
  ) THEN
    EXECUTE 'ALTER TABLE mdx.samples ALTER COLUMN min_freq SET DEFAULT 0.05';
    EXECUTE 'UPDATE mdx.samples SET min_freq = 0.05 WHERE min_freq IS NULL';
  END IF;
  IF EXISTS (
    SELECT 1 FROM information_schema.columns
    WHERE table_schema='mdx' AND table_name='samples' AND column_name='min_alt'
  ) THEN
    EXECUTE 'ALTER TABLE mdx.samples ALTER COLUMN min_alt SET DEFAULT 5';
    EXECUTE 'UPDATE mdx.samples SET min_alt = 5 WHERE min_alt IS NULL';
  END IF;
  -- Rename trial_id -> vpanel (text) if needed
  IF EXISTS (
    SELECT 1 FROM information_schema.columns
    WHERE table_schema='mdx' AND table_name='samples' AND column_name='trial_id'
  ) THEN
    EXECUTE 'ALTER TABLE mdx.samples RENAME COLUMN trial_id TO vpanel';
    -- Ensure type is VARCHAR(100)
    EXECUTE 'ALTER TABLE mdx.samples ALTER COLUMN vpanel TYPE VARCHAR(100) USING vpanel::text';
  END IF;
END$$;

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

-- Epic specimen source mapping (Epic ID -> PCGR code + description)
CREATE TABLE IF NOT EXISTS mdx.epic_specimen_source (
  specimen_source_id INTEGER PRIMARY KEY,
  specimen_source_description VARCHAR(300),
  pcgrcode VARCHAR(100)
);
CREATE INDEX IF NOT EXISTS epic_specimen_source_pcgr_idx ON mdx.epic_specimen_source(pcgrcode);

-- Sequencer capability reference (static lookup seeded from 7.resources/Sequencer_type.csv)
CREATE TABLE IF NOT EXISTS mdx.sequencer_type (
  instrument VARCHAR(150) PRIMARY KEY,
  run_setup VARCHAR(200),
  standalone_bcl2fastq_or_bssh_fastq_generation VARCHAR(200),
  standalone_bcl_convert VARCHAR(200)
);

-- UDI index lookup (static lookup seeded from 7.resources/UDI_ids.csv)
CREATE TABLE IF NOT EXISTS mdx.udi_ids (
  index_id VARCHAR(50) PRIMARY KEY,
  p7_index VARCHAR(100),
  p5_index_reverse_complement VARCHAR(100),
  p5_index VARCHAR(100)
);

-- I5/I7 index lookup tables (static lookup seeded from 7.resources/I5_index_sequence.csv and I7_index_sequence.csv)
CREATE TABLE IF NOT EXISTS mdx.i5_index (
  index_id VARCHAR(50) PRIMARY KEY,
  index_sequence VARCHAR(100) NOT NULL
);
CREATE INDEX IF NOT EXISTS i5_index_seq_idx ON mdx.i5_index(index_sequence);

CREATE TABLE IF NOT EXISTS mdx.i7_index (
  index_id VARCHAR(50) PRIMARY KEY,
  index_sequence VARCHAR(100) NOT NULL
);
CREATE INDEX IF NOT EXISTS i7_index_seq_idx ON mdx.i7_index(index_sequence);

-- BRCA blend reference thresholds (static lookup seeded from 7.resources/*_brca_blend.csv)
CREATE TABLE IF NOT EXISTS mdx.brca_reference (
  id BIGSERIAL PRIMARY KEY,
  pipeline_type VARCHAR(20) NOT NULL,
  gene VARCHAR(50) NOT NULL,
  variant VARCHAR(100) NOT NULL,
  genomic_coordinates VARCHAR(100),
  change VARCHAR(50),
  expected_frequency_text VARCHAR(50),
  expected_frequency_pct NUMERIC(8,4),
  low_text VARCHAR(50),
  low_pct NUMERIC(8,4),
  high_text VARCHAR(50),
  high_pct NUMERIC(8,4),
  source_file VARCHAR(200),
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  CONSTRAINT brca_reference_pipeline_chk CHECK (pipeline_type IN ('somatic', 'germline')),
  CONSTRAINT brca_reference_uniq UNIQUE (pipeline_type, gene, variant, genomic_coordinates)
);
CREATE INDEX IF NOT EXISTS brca_reference_pipeline_idx ON mdx.brca_reference(pipeline_type);
CREATE INDEX IF NOT EXISTS brca_reference_gene_idx ON mdx.brca_reference(gene);

DROP TRIGGER IF EXISTS trg_brca_reference_updated_at ON mdx.brca_reference;
CREATE TRIGGER trg_brca_reference_updated_at
BEFORE UPDATE ON mdx.brca_reference
FOR EACH ROW EXECUTE FUNCTION mdx.set_updated_at();

-- Virtual Panels (vpanels)
CREATE TABLE IF NOT EXISTS mdx.vpanels (
  id           BIGSERIAL PRIMARY KEY,
  name         VARCHAR(200),
  version      VARCHAR(20) NOT NULL DEFAULT '1.0',
  panel_label  VARCHAR(100) NOT NULL DEFAULT '',
  panel_base   VARCHAR(50) NOT NULL DEFAULT '',
  vaf          NUMERIC(6,4) NOT NULL DEFAULT 0.0500,
  active       BOOLEAN NOT NULL DEFAULT TRUE,
  genes        TEXT[] NOT NULL DEFAULT '{}'::text[],
  allowed_panels TEXT[] NOT NULL DEFAULT '{}'::text[],
  created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

DROP TRIGGER IF EXISTS trg_vpanels_updated_at ON mdx.vpanels;
CREATE TRIGGER trg_vpanels_updated_at
BEFORE UPDATE ON mdx.vpanels
FOR EACH ROW EXECUTE FUNCTION mdx.set_updated_at();

-- Backfill: add genes array on existing deployments and migrate from legacy vpanel_genes if present
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM information_schema.columns
    WHERE table_schema='mdx' AND table_name='vpanels' AND column_name='genes'
  ) THEN
    EXECUTE 'ALTER TABLE mdx.vpanels ADD COLUMN genes TEXT[] NOT NULL DEFAULT ''{}''::text[]';
  END IF;
  -- Migrate from legacy mdx.vpanel_genes if table exists and any rows present
  IF EXISTS (
    SELECT 1 FROM information_schema.tables
    WHERE table_schema='mdx' AND table_name='vpanel_genes'
  ) THEN
    -- For each vpanel, set genes to aggregated array if currently empty
    UPDATE mdx.vpanels v
    SET genes = sub.genes
    FROM (
      SELECT vg.vpanel_id AS id, COALESCE(array_agg(vg.gene ORDER BY vg.gene), '{}') AS genes
      FROM mdx.vpanel_genes vg
      GROUP BY vg.vpanel_id
    ) sub
    WHERE v.id = sub.id AND (v.genes IS NULL OR cardinality(v.genes) = 0);
    -- Drop legacy table now that data is migrated
    EXECUTE 'DROP TABLE IF EXISTS mdx.vpanel_genes CASCADE';
  END IF;
END$$;

-- Drop legacy code column if present (full migration to name+version)
DO $$
BEGIN
  IF EXISTS (
    SELECT 1 FROM information_schema.columns
    WHERE table_schema='mdx' AND table_name='vpanels' AND column_name='code'
  ) THEN
    EXECUTE 'ALTER TABLE mdx.vpanels DROP COLUMN code';
  END IF;
END$$;

-- Ensure version/panel columns and uniqueness over (name, version, panel_label)
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM information_schema.columns
    WHERE table_schema='mdx' AND table_name='vpanels' AND column_name='version'
  ) THEN
    EXECUTE 'ALTER TABLE mdx.vpanels ADD COLUMN version VARCHAR(20) NOT NULL DEFAULT ''1.0''';
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM information_schema.columns
    WHERE table_schema='mdx' AND table_name='vpanels' AND column_name='panel_label'
  ) THEN
    EXECUTE 'ALTER TABLE mdx.vpanels ADD COLUMN panel_label VARCHAR(100) NOT NULL DEFAULT ''''';
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM information_schema.columns
    WHERE table_schema='mdx' AND table_name='vpanels' AND column_name='panel_base'
  ) THEN
    EXECUTE 'ALTER TABLE mdx.vpanels ADD COLUMN panel_base VARCHAR(50) NOT NULL DEFAULT ''''';
  END IF;
  IF EXISTS (
    SELECT 1 FROM pg_indexes WHERE schemaname='mdx' AND indexname='vpanels_name_version_uniq'
  ) THEN
    EXECUTE 'DROP INDEX mdx.vpanels_name_version_uniq';
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_indexes WHERE schemaname='mdx' AND indexname='vpanels_name_version_panel_label_uniq'
  ) THEN
    EXECUTE 'CREATE UNIQUE INDEX vpanels_name_version_panel_label_uniq ON mdx.vpanels(name, version, panel_label)';
  END IF;
END$$;

-- Backfill version from name suffix like "... v1.0" or "... V2"
DO $$
DECLARE r RECORD;
BEGIN
  FOR r IN SELECT id, name FROM mdx.vpanels LOOP
    -- Extract version if present at end; case-insensitive 'v'
    PERFORM 1;
    BEGIN
      -- Extract version part
      UPDATE mdx.vpanels SET
        version = COALESCE((regexp_match(name, '(?i)\s*v\s*([0-9]+(?:\.[0-9]+)?)\s*$'))[1], version),
        name    = btrim(regexp_replace(name, '(?i)\s*v\s*[0-9]+(?:\.[0-9]+)?\s*$', ''))
      WHERE id = r.id;
    EXCEPTION WHEN others THEN
      -- Ignore regex failures; leave as-is
      CONTINUE;
    END;
  END LOOP;
END$$;

-- Drop deprecated 'kind' column if present
DO $$
BEGIN
  IF EXISTS (
    SELECT 1 FROM information_schema.columns
    WHERE table_schema='mdx' AND table_name='vpanels' AND column_name='kind'
  ) THEN
    EXECUTE 'ALTER TABLE mdx.vpanels DROP COLUMN kind';
  END IF;
END$$;

-- Enforce presence of genes (non-empty array)
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint c JOIN pg_class t ON t.oid = c.conrelid JOIN pg_namespace n ON n.oid=t.relnamespace
    WHERE c.conname = 'vpanels_genes_presence' AND n.nspname='mdx'
  ) THEN
    EXECUTE 'ALTER TABLE mdx.vpanels ADD CONSTRAINT vpanels_genes_presence CHECK (cardinality(genes) >= 1)';
  END IF;
END$$;

-- Ensure allowed_panels column exists; remove old subset constraint to allow versioned labels
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM information_schema.columns
    WHERE table_schema='mdx' AND table_name='vpanels' AND column_name='allowed_panels'
  ) THEN
    EXECUTE 'ALTER TABLE mdx.vpanels ADD COLUMN allowed_panels TEXT[] NOT NULL DEFAULT ''{}''::text[]';
  END IF;
  IF EXISTS (
    SELECT 1 FROM pg_constraint c JOIN pg_class t ON t.oid = c.conrelid JOIN pg_namespace n ON n.oid=t.relnamespace
    WHERE c.conname = 'vpanels_allowed_subset' AND n.nspname='mdx'
  ) THEN
    EXECUTE 'ALTER TABLE mdx.vpanels DROP CONSTRAINT vpanels_allowed_subset';
  END IF;
END$$;

-- Keep panel_label/panel_base aligned on fresh and reset environments.
DO $$
BEGIN
  UPDATE mdx.vpanels
  SET panel_label = COALESCE(NULLIF(panel_label, ''), COALESCE(allowed_panels[1], '')),
      panel_base = COALESCE(
        NULLIF(panel_base, ''),
        CASE
          WHEN lower(COALESCE(panel_label, allowed_panels[1], '')) LIKE 'rmh200%%' THEN 'RMH200Solid'
          WHEN lower(COALESCE(panel_label, allowed_panels[1], '')) LIKE 'haemonc%%' THEN 'Haemonc'
          ELSE ''
        END
      )
  WHERE panel_label = '' OR panel_base = '';
END$$;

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

-- Drop dependent views before recreating to allow column set changes
DROP VIEW IF EXISTS mdx.v_sample_detail;
DROP VIEW IF EXISTS mdx.v_pool_samples;
DROP VIEW IF EXISTS mdx.v_pool_summary;
DROP VIEW IF EXISTS mdx.vpanels_agg;

-- Views
-- Add vpanel_id to samples if missing and backfill from legacy values
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM information_schema.columns
    WHERE table_schema='mdx' AND table_name='samples' AND column_name='vpanel_id'
  ) THEN
    EXECUTE 'ALTER TABLE mdx.samples ADD COLUMN vpanel_id BIGINT NULL REFERENCES mdx.vpanels(id) ON DELETE SET NULL';
  END IF;

  -- 1) Backfill via legacy vpanels.code if the column still exists
  IF EXISTS (
    SELECT 1 FROM information_schema.columns
    WHERE table_schema='mdx' AND table_name='vpanels' AND column_name='code'
  ) THEN
    EXECUTE 'UPDATE mdx.samples s SET vpanel_id = v.id FROM mdx.vpanels v WHERE s.vpanel_id IS NULL AND s.vpanel IS NOT NULL AND s.vpanel = v.code';
  END IF;

  -- 2) Backfill using name+version parsed from samples.vpanel (supports "Namev1.0" or just "Name")
  -- 2a) Exact version present
  EXECUTE $bv$
    WITH parsed AS (
      SELECT s.id AS sid,
             btrim(regexp_replace(s.vpanel, '(?i)\s*v\s*[0-9]+(?:\.[0-9]+)?\s*$', '')) AS base,
             (regexp_match(s.vpanel, '(?i)\s*v\s*([0-9]+(?:\.[0-9]+)?)\s*$'))[1] AS ver
      FROM mdx.samples s
      WHERE s.vpanel_id IS NULL AND s.vpanel IS NOT NULL
    )
    UPDATE mdx.samples s
    SET vpanel_id = v.id
    FROM parsed p
    JOIN mdx.vpanels v ON v.name = p.base AND v.version = p.ver
    WHERE s.id = p.sid AND p.ver IS NOT NULL
  $bv$;

  -- 2b) No version present: pick latest major version for the name
  EXECUTE $bnv$
    WITH parsed AS (
      SELECT s.id AS sid,
             btrim(s.vpanel) AS base
      FROM mdx.samples s
      WHERE s.vpanel_id IS NULL AND s.vpanel IS NOT NULL AND NOT (s.vpanel ~* '\\bv\\s*[0-9]+(\\.[0-9]+)?\\s*$')
    ), latest AS (
      SELECT v1.id, v1.name
      FROM mdx.vpanels v1
      JOIN (
        SELECT name, MAX(COALESCE(NULLIF(split_part(version, '.', 1), '')::int, 0)) AS maj
        FROM mdx.vpanels
        GROUP BY name
      ) m ON m.name = v1.name AND COALESCE(NULLIF(split_part(v1.version, '.', 1), '')::int, 0) = m.maj
    )
    UPDATE mdx.samples s
    SET vpanel_id = l.id
    FROM parsed p
    JOIN latest l ON l.name = p.base
    WHERE s.id = p.sid
  $bnv$;
END$$;

CREATE VIEW mdx.v_pool_summary AS
SELECT
  p.id,
  p.pool_code,
  p.name,
  p.run_folder_id,
  COUNT(s.id)                      AS sample_count,
  MAX(r.set_up_date)               AS last_run_at
FROM mdx.pools p
LEFT JOIN mdx.runs r ON r.pool_id = p.id
LEFT JOIN mdx.samples s ON s.pool_id = p.id
GROUP BY p.id;

CREATE VIEW mdx.v_pool_samples AS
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
  s.updated_at,
  s.external
FROM mdx.pools p
JOIN mdx.samples s ON s.pool_id = p.id;

CREATE VIEW mdx.v_sample_detail AS
SELECT
  s.id,
  s.run_id,
  s.pool_id,
  s.molecular_sample_id,
  s.ngs_sample_name,
  s.sample_name_t,
  s.sample_name_n,
  s.tumour_type,
  s.target_bed,
  s.tumour_content,
  s.coverage,
  s.min_freq,
  s.min_alt,
  s.amp,
  s.del,
  s.vpanel,
  s.vpanel_id,
  s.external,
  s.status,
  s.analysed,
  s.metadata,
  s.created_at,
  s.updated_at,
  r.run_name
FROM mdx.samples s
LEFT JOIN mdx.runs r ON r.id = s.run_id;

-- Aggregated vpanels view (genes column already stores array)
CREATE VIEW mdx.vpanels_agg AS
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
FROM mdx.vpanels v;

-- === MultiQC ingestion table ==============================================
-- We store the full MultiQC JSON as a single JSONB document per import.
-- This is the canonical source; other per-file tables are removed.

-- Imports registry
CREATE TABLE IF NOT EXISTS mdx.mqc_imports (
  id BIGSERIAL PRIMARY KEY,
  source_name TEXT,
  source_hash TEXT,
  multiqc_version TEXT,
  notes TEXT,
  imported_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS mqc_imports_time_idx ON mdx.mqc_imports(imported_at DESC);

-- Raw MultiQC payload per import
CREATE TABLE IF NOT EXISTS mdx.mqc_multiqc_data (
  id BIGSERIAL PRIMARY KEY,
  import_id BIGINT NOT NULL REFERENCES mdx.mqc_imports(id) ON DELETE CASCADE,
  data JSONB NOT NULL,
  imported_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS mqc_multiqc_data_import_idx ON mdx.mqc_multiqc_data(import_id);
CREATE INDEX IF NOT EXISTS mqc_multiqc_data_gin ON mdx.mqc_multiqc_data USING GIN (data);

-- Mapping MultiQC sample names to our samples
CREATE TABLE IF NOT EXISTS mdx.mqc_sample_map (
  id BIGSERIAL PRIMARY KEY,
  import_id BIGINT NOT NULL REFERENCES mdx.mqc_imports(id) ON DELETE CASCADE,
  external_sample_name TEXT NOT NULL,
  sample_id BIGINT REFERENCES mdx.samples(id) ON DELETE SET NULL,
  matched BOOLEAN NOT NULL DEFAULT FALSE,
  notes TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS mqc_sample_map_uniq ON mdx.mqc_sample_map(import_id, external_sample_name);
CREATE INDEX IF NOT EXISTS mqc_sample_map_sample_idx ON mdx.mqc_sample_map(sample_id);

-- Derived table focused on report_general_stats_data (per-sample JSON)
CREATE TABLE IF NOT EXISTS mdx.mqc_general_stats (
  id BIGSERIAL PRIMARY KEY,
  import_id BIGINT NOT NULL REFERENCES mdx.mqc_imports(id) ON DELETE CASCADE,
  sample_id BIGINT NOT NULL REFERENCES mdx.samples(id) ON DELETE CASCADE,
  run_id BIGINT REFERENCES mdx.runs(id) ON DELETE SET NULL,
  data JSONB NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS mqc_general_stats_import_idx ON mdx.mqc_general_stats(import_id);
CREATE INDEX IF NOT EXISTS mqc_general_stats_sample_idx ON mdx.mqc_general_stats(sample_id);

-- QC Coverage metrics (external files)
CREATE TABLE IF NOT EXISTS mdx.qc_coverage_metrics (
  id BIGSERIAL PRIMARY KEY,
  sample_id BIGINT NOT NULL REFERENCES mdx.samples(id) ON DELETE CASCADE,
  run_id BIGINT REFERENCES mdx.runs(id) ON DELETE SET NULL,
  aligned_bases_pct NUMERIC(6,2),
  avg_alignment_cov NUMERIC(10,2),
  aligned_reads_pct NUMERIC(6,2),
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS qc_cov_metrics_sample_idx ON mdx.qc_coverage_metrics(sample_id);
CREATE INDEX IF NOT EXISTS qc_cov_metrics_run_idx ON mdx.qc_coverage_metrics(run_id);

-- InterOp run metrics (Illumina)
CREATE TABLE IF NOT EXISTS mdx.interop_run_summary (
  id BIGSERIAL PRIMARY KEY,
  run_id BIGINT REFERENCES mdx.runs(id) ON DELETE SET NULL,
  run_folder VARCHAR(200) UNIQUE NOT NULL,
  cluster_count NUMERIC,
  cluster_count_pf NUMERIC,
  error_rate NUMERIC,
  first_cycle_intensity NUMERIC,
  percent_aligned NUMERIC,
  percent_gt_q30 NUMERIC,
  percent_occupancy_proxy NUMERIC,
  percent_occupied NUMERIC,
  projected_yield_g NUMERIC,
  reads NUMERIC,
  reads_pf NUMERIC,
  yield_g NUMERIC,
  extras JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS interop_run_summary_run_idx ON mdx.interop_run_summary(run_id);
CREATE INDEX IF NOT EXISTS interop_run_summary_folder_idx ON mdx.interop_run_summary(run_folder);

CREATE TABLE IF NOT EXISTS mdx.interop_lane_metrics (
  id BIGSERIAL PRIMARY KEY,
  run_id BIGINT REFERENCES mdx.runs(id) ON DELETE SET NULL,
  run_folder VARCHAR(200) NOT NULL,
  lane INTEGER NOT NULL,
  cluster_count NUMERIC,
  cluster_count_pf NUMERIC,
  error_rate NUMERIC,
  first_cycle_intensity NUMERIC,
  percent_aligned NUMERIC,
  percent_gt_q30 NUMERIC,
  percent_occupancy_proxy NUMERIC,
  percent_occupied NUMERIC,
  projected_yield_g NUMERIC,
  reads NUMERIC,
  reads_pf NUMERIC,
  yield_g NUMERIC,
  extras JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  UNIQUE(run_folder, lane)
);
CREATE INDEX IF NOT EXISTS interop_lane_metrics_run_idx ON mdx.interop_lane_metrics(run_id);
"""


def hash_password(plaintext: str) -> str:
    from argon2 import PasswordHasher
    return PasswordHasher().hash(plaintext)


def _parse_samplesheet(path: Path) -> list[dict]:
    """Parse the project samplesheet CSV.

    Teaching note:
    - The file begins with a commented metadata line starting with '##'. We skip those.
    - Columns used: proj_id/pool_id, samp_id, samp_name, run_id, vpanel, tumour_type, tumour_content.
    """
    import csv
    rows: list[dict] = []
    with path.open("r", newline="") as fh:
        # Skip leading comment lines
        first = fh.readline()
        if not first.startswith("proj_id,"):
            header = fh.readline()
        else:
            header = first
        fh.seek(0)
        # Build a reader that ignores lines starting with '##'
        class NoComment:
            def __init__(self, f):
                self.f = f
            def __iter__(self):
                for line in self.f:
                    if line.startswith("##"):
                        continue
                    yield line
        reader = csv.DictReader(NoComment(fh))
        for r in reader:
            rows.append(r)
    return rows


def _seed_epic_specimen_source(conn) -> None:
    """Seed mdx.epic_specimen_source from local CSV if present."""
    import csv
    csv_path = ROOT / "7.resources" / "EpicSpecimenSource.csv"
    if not csv_path.exists():
        print(f"[seed] epic_specimen_source: skipped (file not found: {csv_path})")
        return
    print(f"[seed] epic_specimen_source: loading from {csv_path}")
    rows = []
    with csv_path.open("r", newline="") as fh:
        reader = csv.DictReader(fh)
        for r in reader:
            sid = (r.get("SpecimenSourceID") or "").strip()
            desc = (r.get("SpecimenSourceDescription") or "").strip() or None
            pcgr = (r.get("PCGRcode") or "").strip() or None
            if not sid:
                continue
            try:
                sid_i = int(sid)
            except Exception:
                continue
            rows.append({"sid": sid_i, "desc": desc, "pcgr": pcgr})
    if not rows:
        print("[seed] epic_specimen_source: skipped (no valid rows parsed)")
        return
    # Upsert to make reruns idempotent
    for r in rows:
        conn.execute(
            text(
                """
                INSERT INTO mdx.epic_specimen_source (specimen_source_id, specimen_source_description, pcgrcode)
                VALUES (:sid, :desc, :pcgr)
                ON CONFLICT (specimen_source_id)
                DO UPDATE SET specimen_source_description = EXCLUDED.specimen_source_description,
                              pcgrcode = EXCLUDED.pcgrcode
                """
            ),
            r,
        )
    print(f"[seed] epic_specimen_source: upserted {len(rows)} row(s)")


def _seed_sequencer_type(conn) -> None:
    """Seed mdx.sequencer_type from local CSV if present."""
    import csv
    csv_path = ROOT / "7.resources" / "Sequencer_type.csv"
    if not csv_path.exists():
        print(f"[seed] sequencer_type: skipped (file not found: {csv_path})")
        return
    print(f"[seed] sequencer_type: loading from {csv_path}")
    rows = []
    with csv_path.open("r", newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        for r in reader:
            instrument = (r.get("Instrument") or "").strip()
            run_setup = (r.get("Run setup") or "").strip() or None
            standalone_fastq = (r.get("Standalone bcl2fastq or BSSH FASTQ Generation") or "").strip() or None
            standalone_bcl_convert = (r.get("Standalone BCL Convert") or "").strip() or None
            if not instrument:
                continue
            rows.append(
                {
                    "instrument": instrument,
                    "run_setup": run_setup,
                    "standalone_fastq": standalone_fastq,
                    "standalone_bcl_convert": standalone_bcl_convert,
                }
            )
    if not rows:
        print("[seed] sequencer_type: skipped (no valid rows parsed)")
        return
    for r in rows:
        conn.execute(
            text(
                """
                INSERT INTO mdx.sequencer_type (
                  instrument,
                  run_setup,
                  standalone_bcl2fastq_or_bssh_fastq_generation,
                  standalone_bcl_convert
                )
                VALUES (:instrument, :run_setup, :standalone_fastq, :standalone_bcl_convert)
                ON CONFLICT (instrument)
                DO UPDATE SET run_setup = EXCLUDED.run_setup,
                              standalone_bcl2fastq_or_bssh_fastq_generation = EXCLUDED.standalone_bcl2fastq_or_bssh_fastq_generation,
                              standalone_bcl_convert = EXCLUDED.standalone_bcl_convert
                """
            ),
            r,
        )
    print(f"[seed] sequencer_type: upserted {len(rows)} row(s)")


def _seed_udi_ids(conn) -> None:
    """Seed mdx.udi_ids from local CSV if present."""
    import csv
    csv_path = ROOT / "7.resources" / "UDI_ids.csv"
    if not csv_path.exists():
        print(f"[seed] udi_ids: skipped (file not found: {csv_path})")
        return
    print(f"[seed] udi_ids: loading from {csv_path}")
    rows = []
    with csv_path.open("r", newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        for r in reader:
            index_id = (r.get("Index ID") or "").strip()
            p7_index = (r.get("P7 Index") or "").strip() or None
            p5_index_rc = (r.get("P5 Index Reverse Complement") or "").strip() or None
            p5_index = (r.get("P5 Index") or "").strip() or None
            if not index_id:
                continue
            rows.append(
                {
                    "index_id": index_id,
                    "p7_index": p7_index,
                    "p5_index_rc": p5_index_rc,
                    "p5_index": p5_index,
                }
            )
    if not rows:
        print("[seed] udi_ids: skipped (no valid rows parsed)")
        return
    for r in rows:
        conn.execute(
            text(
                """
                INSERT INTO mdx.udi_ids (index_id, p7_index, p5_index_reverse_complement, p5_index)
                VALUES (:index_id, :p7_index, :p5_index_rc, :p5_index)
                ON CONFLICT (index_id)
                DO UPDATE SET p7_index = EXCLUDED.p7_index,
                              p5_index_reverse_complement = EXCLUDED.p5_index_reverse_complement,
                              p5_index = EXCLUDED.p5_index
                """
            ),
            r,
        )
    print(f"[seed] udi_ids: upserted {len(rows)} row(s)")


def _seed_i_index_table(conn, table_name: str, csv_name: str, seed_label: str) -> None:
    """Seed mdx.i5_index/mdx.i7_index from local CSV if present."""
    import csv
    csv_path = ROOT / "7.resources" / csv_name
    if not csv_path.exists():
        print(f"[seed] {seed_label}: skipped (file not found: {csv_path})")
        return
    print(f"[seed] {seed_label}: loading from {csv_path}")

    rows = []
    with csv_path.open("r", newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        for r in reader:
            index_id = (r.get("Index_ID") or r.get("Index ID") or "").strip()
            index_sequence = (r.get("Index_Sequence") or r.get("Index Sequence") or "").strip().upper()
            if not index_id or not index_sequence:
                continue
            rows.append({"index_id": index_id, "index_sequence": index_sequence})
    if not rows:
        print(f"[seed] {seed_label}: skipped (no valid rows parsed)")
        return

    for r in rows:
        conn.execute(
            text(
                f"""
                INSERT INTO mdx.{table_name} (index_id, index_sequence)
                VALUES (:index_id, :index_sequence)
                ON CONFLICT (index_id)
                DO UPDATE SET index_sequence = EXCLUDED.index_sequence
                """
            ),
            r,
        )
    print(f"[seed] {seed_label}: upserted {len(rows)} row(s)")


def _parse_percent_like(raw: str) -> float | None:
    """Best-effort parser for strings like '50%', '5.4', '<0.01', '0.01<'."""
    txt = (raw or "").strip()
    if not txt:
        return None
    # Keep only numeric content; relational direction is preserved in *_text columns.
    num_txt = txt.replace("%", "").replace("<", "").replace(">", "").strip()
    try:
        return float(num_txt)
    except Exception:
        return None


def _seed_brca_reference(conn) -> None:
    """Seed mdx.brca_reference from germline/somatic BRCA blend CSV files."""
    import csv

    csv_map = {
        "germline": ROOT / "7.resources" / "germline_brca_blend.csv",
        "somatic": ROOT / "7.resources" / "somatic_brca_blend.csv",
    }
    total_upserts = 0

    for pipeline_type, csv_path in csv_map.items():
        if not csv_path.exists():
            print(f"[seed] brca_reference/{pipeline_type}: skipped (file not found: {csv_path})")
            continue

        print(f"[seed] brca_reference/{pipeline_type}: loading from {csv_path}")
        rows = []
        with csv_path.open("r", newline="", encoding="utf-8-sig") as fh:
            reader = csv.DictReader(fh)
            for r in reader:
                gene = (r.get("Gene") or "").strip().upper()
                variant = (r.get("Variant") or "").strip()
                coords = (r.get("Genomic coordinates") or r.get("Genomic coordinates (Hg38)") or "").strip() or None
                change = (r.get("Change") or "").strip() or None
                expected = (r.get("Expected Frequency") or "").strip() or None
                low = (r.get("Low") or "").strip() or None
                high = (r.get("High") or "").strip() or None
                if not gene or not variant:
                    continue
                rows.append(
                    {
                        "pipeline_type": pipeline_type,
                        "gene": gene,
                        "variant": variant,
                        "genomic_coordinates": coords,
                        "change": change,
                        "expected_frequency_text": expected,
                        "expected_frequency_pct": _parse_percent_like(expected),
                        "low_text": low,
                        "low_pct": _parse_percent_like(low),
                        "high_text": high,
                        "high_pct": _parse_percent_like(high),
                        "source_file": csv_path.name,
                    }
                )

        if not rows:
            print(f"[seed] brca_reference/{pipeline_type}: skipped (no valid rows parsed)")
            continue

        for row in rows:
            conn.execute(
                text(
                    """
                    INSERT INTO mdx.brca_reference (
                      pipeline_type, gene, variant, genomic_coordinates, change,
                      expected_frequency_text, expected_frequency_pct,
                      low_text, low_pct, high_text, high_pct,
                      source_file
                    )
                    VALUES (
                      :pipeline_type, :gene, :variant, :genomic_coordinates, :change,
                      :expected_frequency_text, :expected_frequency_pct,
                      :low_text, :low_pct, :high_text, :high_pct,
                      :source_file
                    )
                    ON CONFLICT (pipeline_type, gene, variant, genomic_coordinates)
                    DO UPDATE
                    SET change = EXCLUDED.change,
                        expected_frequency_text = EXCLUDED.expected_frequency_text,
                        expected_frequency_pct = EXCLUDED.expected_frequency_pct,
                        low_text = EXCLUDED.low_text,
                        low_pct = EXCLUDED.low_pct,
                        high_text = EXCLUDED.high_text,
                        high_pct = EXCLUDED.high_pct,
                        source_file = EXCLUDED.source_file
                    """
                ),
                row,
            )
        total_upserts += len(rows)
        print(f"[seed] brca_reference/{pipeline_type}: upserted {len(rows)} row(s)")

    print(f"[seed] brca_reference: total upserted {total_upserts} row(s)")


def main() -> None:
    parser = argparse.ArgumentParser(description="Initialize MarsGenLab demo database")
    parser.add_argument(
        "--reset",
        action="store_true",
        help=(
            "Drop and recreate the mdx schema before seeding. "
            "Note: dataset seeding is skipped on --reset unless explicitly provided via "
            "--seed-samplesheet or SAMPLESHEET env var."
        ),
    )
    parser.add_argument(
        "--seed-samplesheet",
        type=str,
        default=None,
        help=(
            "Path to a samplesheet CSV to seed a demo dataset. "
            "Overrides SAMPLESHEET env var if provided."
        ),
    )
    args = parser.parse_args()
    load_env()
    db_url = os.getenv("DATABASE_URL", "postgresql:///mdx?host=/tmp")
    engine = create_engine(
        normalize_db_url(db_url),
        connect_args={"options": "-c search_path=mdx,public"},
        pool_pre_ping=True,
    )

    print("Connecting to:", db_url)
    with engine.begin() as conn:
        # Optional reset to avoid duplicates
        if args.reset:
            # Teaching note: This is destructive for the mdx schema; keep data elsewhere if needed.
            conn.exec_driver_sql("DROP SCHEMA IF EXISTS mdx CASCADE;")
        # Create schema and core objects
        conn.exec_driver_sql(SCHEMA_SQL)

        # Seed admin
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
        _seed_epic_specimen_source(conn)
        _seed_sequencer_type(conn)
        _seed_udi_ids(conn)
        _seed_i_index_table(conn, "i5_index", "I5_index_sequence.csv", "i5_index")
        _seed_i_index_table(conn, "i7_index", "I7_index_sequence.csv", "i7_index")
        _seed_brca_reference(conn)

        # Rebuild test dataset from a samplesheet if explicitly provided.
        # Teaching note:
        # - Previously this script defaulted to ROOT/Pool_3846.hpc.csv, which could make it look like
        #   --reset "didn't remove" Pool_3846 because it was immediately re-seeded. To be explicit and
        #   safer, we now only seed when you pass --seed-samplesheet or set SAMPLESHEET env var.
        # - For convenience (non-reset runs), we keep a best-effort default to ROOT/Pool_3846.hpc.csv
        #   only if it exists locally.
        env_samplesheet = os.getenv("SAMPLESHEET")
        default_sheet = (ROOT / "Pool_3846.hpc.csv").resolve()
        if args.seed_samplesheet:
            samplesheet = args.seed_samplesheet
        elif env_samplesheet:
            samplesheet = env_samplesheet
        elif not args.reset and default_sheet.exists():
            samplesheet = str(default_sheet)
        else:
            samplesheet = None

        sp = Path(samplesheet) if samplesheet else None
        if sp and sp.exists():
            rows = _parse_samplesheet(sp)
            if not rows:
                print("Samplesheet found but empty:", sp)
            else:
                # Determine single pool code; default to first row pool_id or proj_id
                pool_code = rows[0].get("pool_id") or rows[0].get("proj_id") or "POOL"
                pool_id = conn.execute(
                    text("INSERT INTO mdx.pools (pool_code, name) VALUES (:c, :n) ON CONFLICT (pool_code) DO NOTHING RETURNING id"),
                    {"c": pool_code, "n": pool_code},
                ).scalar()
                if pool_id is None:
                    pool_id = conn.execute(text("SELECT id FROM mdx.pools WHERE pool_code=:c"), {"c": pool_code}).scalar_one()

                # Optional: insert distinct panels from vpanel column
                panels: dict[str, int] = {}
                for vp in sorted({r.get("vpanel") for r in rows if r.get("vpanel")}):
                    pid = conn.execute(
                        text("INSERT INTO mdx.panels (ngs_panel, name) VALUES (:p,:p) ON CONFLICT (ngs_panel) DO NOTHING RETURNING id"),
                        {"p": vp},
                    ).scalar()
                    if pid is None:
                        pid = conn.execute(text("SELECT id FROM mdx.panels WHERE ngs_panel=:p"), {"p": vp}).scalar_one()
                    panels[vp] = int(pid)

                # Create runs for each unique run_id in the sheet; panel_id left NULL (mixed panels)
                run_ids: dict[str, int] = {}
                for rid in sorted({r.get("run_id") for r in rows if r.get("run_id")}):
                    db_rid = conn.execute(
                        text("INSERT INTO mdx.runs (run_name, set_up_date, pool_id, pipeline, panel_id, analysed) VALUES (:r, NOW(), :pool, 'demo', NULL, TRUE) ON CONFLICT (run_name) DO NOTHING RETURNING id"),
                        {"r": rid, "pool": pool_id},
                    ).scalar()
                    if db_rid is None:
                        db_rid = conn.execute(text("SELECT id FROM mdx.runs WHERE run_name=:r"), {"r": rid}).scalar_one()
                    run_ids[rid] = int(db_rid)

                # Insert samples
                for r in rows:
                    rid_name = r.get("run_id")
                    rid = run_ids.get(rid_name) if rid_name else None
                    tumour_type = r.get("tumour_type") or None
                    tc_raw = r.get("tumour_content")
                    tc = None
                    try:
                        tc = float(tc_raw) if tc_raw not in (None, "") else None
                    except Exception:
                        tc = None
                    msid_val = r.get("samp_id")
                    ngs_val = r.get("samp_name") or msid_val
                    is_external = is_technical_sample((msid_val, ngs_val), vpanel=r.get("vpanel"))
                    conn.execute(
                        text(
                            """
                            INSERT INTO mdx.samples (
                              run_id, pool_id, molecular_sample_id, ngs_sample_name, sample_name_t,
                              tumour_type, tumour_content, external, status, analysed, metadata
                            ) VALUES (:run, :pool, :msid, :ngs, :ngs, :tt, :tc, :external, 'processing', TRUE, '{}'::jsonb)
                            ON CONFLICT DO NOTHING
                            """
                        ),
                        {
                            "run": rid,
                            "pool": pool_id,
                            "msid": msid_val,
                            "ngs": ngs_val,
                            "tt": tumour_type,
                            "tc": tc,
                            "external": is_external,
                        },
                    )
                print(f"Seeded pool {pool_code} with {len(rows)} samples across {len(run_ids)} run(s) from samplesheet")
        else:
            # Make the decision explicit so users understand why Pool_3846 may or may not appear post-reset
            if args.reset and not samplesheet:
                print("--reset detected and no samplesheet provided; skipping dataset seed.")
            else:
                print("Samplesheet not found or not provided (skipping dataset seed)", str(sp) if sp else "")

        # No additional demo pools or auto-generated samples; dataset comes from samplesheet.

    print("Database initialized and demo data seeded.")
    print("Admin:", os.getenv("SEED_ADMIN_EMAIL", "admin@example.com"), "Password:", os.getenv("SEED_ADMIN_PASSWORD", "admin123"))


if __name__ == "__main__":
    main()
