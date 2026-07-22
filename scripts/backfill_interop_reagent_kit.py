"""Backfill mdx.interop_run_summary.reagent_kit from RunParameters.xml.

Usage:
  export DATABASE_URL=postgresql+psycopg://mdx:mdx@db:5432/mdx
  python -m scripts.backfill_interop_reagent_kit --root /data/runs

Teaching note:
- This script updates existing run-summary rows from the mounted Illumina run
  folders. Future imports populate the same column during the import path.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path

from sqlalchemy import create_engine, text

from app.services.run_parameters import parse_reagent_kit_for_run


def _norm_url(url: str) -> str:
    return "postgresql+psycopg://" + url[len("postgresql://") :] if url.startswith("postgresql://") else url


def backfill(root: Path, database_url: str) -> dict[str, int]:
    engine = create_engine(
        _norm_url(database_url),
        pool_pre_ping=True,
        connect_args={"options": "-c search_path=mdx,public"},
    )

    scanned = 0
    updated = 0
    missing_xml = 0
    missing_reagent = 0

    with engine.begin() as conn:
        rows = conn.execute(
            text(
                """
                SELECT run_folder
                FROM mdx.interop_run_summary
                ORDER BY run_folder
                """
            )
        ).mappings().all()

        for row in rows:
            scanned += 1
            run_folder = str(row["run_folder"])
            run_parameters = root / run_folder / "RunParameters.xml"
            if not run_parameters.exists():
                missing_xml += 1
                continue

            reagent_kit = parse_reagent_kit_for_run(root, run_folder)
            if not reagent_kit:
                missing_reagent += 1
                continue

            result = conn.execute(
                text(
                    """
                    UPDATE mdx.interop_run_summary
                    SET reagent_kit = :reagent_kit
                    WHERE run_folder = :run_folder
                      AND reagent_kit IS DISTINCT FROM :reagent_kit
                    """
                ),
                {"run_folder": run_folder, "reagent_kit": reagent_kit},
            )
            updated += int(result.rowcount or 0)

    return {
        "scanned": scanned,
        "updated": updated,
        "missing_xml": missing_xml,
        "missing_reagent": missing_reagent,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Backfill InterOp reagent kits from RunParameters.xml")
    parser.add_argument("--root", default=os.getenv("INTEROP_ROOT") or os.getenv("RUNS_WATCH_ROOT") or "/data/runs")
    parser.add_argument("--database-url", default=os.getenv("DATABASE_URL", "postgresql:///mdx?host=/tmp"))
    args = parser.parse_args()

    summary = backfill(Path(args.root), args.database_url)
    print(
        "Backfilled reagent kits: "
        f"scanned={summary['scanned']} updated={summary['updated']} "
        f"missing_xml={summary['missing_xml']} missing_reagent={summary['missing_reagent']}"
    )


if __name__ == "__main__":
    main()
