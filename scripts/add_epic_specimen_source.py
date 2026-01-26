"""
One-off helper: create mdx.epic_specimen_source and optionally import a CSV.

Schema
- Table: mdx.epic_specimen_source
  - specimen_source_id          NUMERIC PRIMARY KEY
  - specimen_source_description VARCHAR
  - pcgrcode                    VARCHAR

CSV import (optional)
- Accepts headers in original casing (SpecimenSourceID, SpecimenSourceDescription, PCGRcode)
  or any case/spacing variant; we normalize them to snake_case keys.
- Upserts rows on specimen_source_id.

Usage
- Ensure DATABASE_URL is set (or .env present). Then:
  python scripts/add_epic_specimen_source.py              # create table only
  python scripts/add_epic_specimen_source.py --csv path/to/EpicSpecimenSource.csv
"""
from __future__ import annotations

import argparse
import csv
import os
import sys
from pathlib import Path
from typing import Dict

from sqlalchemy import create_engine, text


def load_env() -> None:
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except Exception:
        pass


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    from app.config import normalize_db_url
except Exception:
    def normalize_db_url(url: str) -> str:
        if url.startswith("postgresql://"):
            return "postgresql+psycopg://" + url[len("postgresql://") :]
        return url


DDL = r"""
CREATE SCHEMA IF NOT EXISTS mdx;
SET search_path = mdx, public;

CREATE TABLE IF NOT EXISTS mdx.epic_specimen_source (
  specimen_source_id NUMERIC PRIMARY KEY,
  specimen_source_description VARCHAR,
  pcgrcode VARCHAR
);

-- Optional, helpful indexes
CREATE INDEX IF NOT EXISTS epic_specimen_source_pcgr_idx ON mdx.epic_specimen_source (pcgrcode);
CREATE INDEX IF NOT EXISTS epic_specimen_source_desc_idx ON mdx.epic_specimen_source (specimen_source_description);

-- Compatibility view (CamelCase) for ad-hoc use
CREATE OR REPLACE VIEW mdx."EpicSpecimenSource" AS
SELECT
  specimen_source_id          AS "SpecimenSourceID",
  specimen_source_description AS "SpecimenSourceDescription",
  pcgrcode                    AS "PCGRcode"
FROM mdx.epic_specimen_source;
"""


def _norm_key(k: str) -> str:
    k0 = (k or "").strip()
    k0 = k0.replace(" ", "_").replace("-", "_")
    return k0.lower()


def main() -> None:
    load_env()
    ap = argparse.ArgumentParser(description="Create epic_specimen_source and optionally import CSV")
    ap.add_argument("--csv", dest="csv_path", help="Path to EpicSpecimenSource CSV", default=None)
    args = ap.parse_args()

    url = os.getenv("DATABASE_URL") or "postgresql://mdx:mdx@127.0.0.1:5432/mdx"
    engine = create_engine(normalize_db_url(url))

    with engine.begin() as conn:
        conn.execute(text(DDL))
        print("Created mdx.epic_specimen_source (idempotent).")

        if args.csv_path:
            path = Path(args.csv_path)
            if not path.exists():
                raise SystemExit(f"CSV not found: {path}")
            rows = 0
            with path.open("r", newline="", encoding="utf-8-sig") as fh:
                rdr = csv.DictReader(fh)
                for rec in rdr:
                    # Normalize and map expected columns
                    mapping: Dict[str, str] = { _norm_key(k): v for k, v in (rec or {}).items() }
                    sid = mapping.get("specimensourceid") or mapping.get("specimen_source_id")
                    sdesc = mapping.get("specimensourcedescription") or mapping.get("specimen_source_description")
                    pcgr = mapping.get("pcgrcode") or mapping.get("pcgr_code")
                    if sid is None or (str(sid).strip() == ""):
                        continue
                    # Upsert on primary key
                    conn.execute(
                        text(
                            """
                            INSERT INTO mdx.epic_specimen_source (specimen_source_id, specimen_source_description, pcgrcode)
                            VALUES (:id, :desc, :pcgr)
                            ON CONFLICT (specimen_source_id) DO UPDATE SET
                              specimen_source_description = EXCLUDED.specimen_source_description,
                              pcgrcode = EXCLUDED.pcgrcode
                            """
                        ),
                        {"id": sid, "desc": sdesc, "pcgr": pcgr},
                    )
                    rows += 1
            print(f"Imported {rows} rows from {path}")


if __name__ == "__main__":
    main()

