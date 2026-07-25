from __future__ import annotations

"""
Seed a large, realistic mock MarsGenLab dataset.

Teaching note:
- This script is intentionally additive. It creates mostly normal Pool_XXXX
  records so graph symbols and filters behave like production data, while still
  sprinkling in a few non-standard pool IDs to exercise diamond marker handling.
- It writes through the same core tables the application reads: pools, runs,
  samples, InterOp summaries, lane metrics, coverage metrics, and MultiQC
  general stats.
- Pass --reset-mock-data to remove old mock rows first, including the older
  Pool_MOCK-only shape, before inserting a fresh representative dataset.
- Use this for local/dev performance testing, not production.
"""

import argparse
from datetime import date, datetime, timedelta, timezone
import json
import math
import random
import re
from typing import Any

from sqlalchemy import MetaData, Table, text
from sqlalchemy.dialects.postgresql import insert

from app.db import engine, session_scope

# Keep this load-test script readable even when the web app is configured with
# SQL_ECHO=true for normal development debugging.
engine.echo = False


TARGET_BED_WEIGHTS = [
    ("RMH200Solidv3", 45),
    ("GaleasHereditary", 28),
    ("Haemoncv3", 18),
    ("ct_PAED_Diagnostic2", 6),
    ("WGS", 3),
]

PIPELINE_WEIGHTS = [
    ("Somatic", 72),
    ("Germline", 16),
    ("cfDNA", 6),
    ("Mixed", 6),
]

STATUS_WEIGHTS = [
    ("processed", 82),
    ("completed", 14),
    ("pipeline", 4),
]

TUMOUR_TYPES = [
    "0|Any",
    "1|Lung",
    "2|Breast",
    "3|Colorectal",
    "4|Melanoma",
    "5|Haematological",
    "6|CNS",
    "7|Sarcoma",
]

DEFAULT_POOLS_PER_WEEK = 5
MOCK_REAGENT_KITS = ["1.5B 300c", "SP300", "S1300"]
NON_STANDARD_POOL_EVERY = 25
MOCK_TOTAL_READS = 2.74e9
MOCK_TOTAL_CLUSTER_COUNT = 2.74e9


def _weighted_choice(rng: random.Random, weighted: list[tuple[str, int]]) -> str:
    values = [x[0] for x in weighted]
    weights = [x[1] for x in weighted]
    return rng.choices(values, weights=weights, k=1)[0]


def _target_bed_for_pipeline(rng: random.Random, pipeline: str) -> str:
    if pipeline == "Germline":
        return rng.choices(
            ["GaleasHereditary", "RMH200Solidv3"],
            weights=[86, 14],
            k=1,
        )[0]
    if pipeline == "cfDNA":
        return rng.choices(
            ["ct_PAED_Diagnostic2", "WGS", "RMH200Solidv3"],
            weights=[72, 20, 8],
            k=1,
        )[0]
    if pipeline == "Mixed":
        return rng.choices(
            ["RMH200Solidv3", "Haemoncv3", "WGS", "ct_PAED_Diagnostic2"],
            weights=[36, 34, 16, 14],
            k=1,
        )[0]
    return _weighted_choice(rng, TARGET_BED_WEIGHTS)


def _canonical_panel_base(target_bed: str) -> str:
    lowered = (target_bed or "").lower()
    if "rmh200solid" in lowered:
        return "RMH200Solid"
    if "haemonc" in lowered:
        return "Haemonc"
    if "galeashereditary" in lowered:
        return "GaleasHereditary"
    return target_bed or ""


def _sample_count_for_pipeline(rng: random.Random, pipeline: str) -> int:
    if pipeline == "Germline":
        return rng.randint(115, 185)
    if pipeline == "cfDNA":
        return rng.randint(42, 78)
    if pipeline == "Mixed":
        return rng.randint(82, 132)
    return rng.randint(82, 112)


def _default_date_start(date_years: float) -> date:
    """Start the synthetic data half a window before today.

    Teaching note:
    - For load testing, future-dated rows are useful because they exercise date
      sorting and plotting code that should not assume all sequencing happened
      in the past.
    - We keep this as a date window instead of hard-coded years so the script
      stays useful as the project moves forward.
    """
    half_window_days = round(max(date_years, 0.1) * 365.25 / 2)
    return datetime.now(timezone.utc).date() - timedelta(days=half_window_days)


def _parse_iso_date(value: str) -> date:
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError as exc:
        raise argparse.ArgumentTypeError("date must be YYYY-MM-DD") from exc


def _pool_count_for_weekly_window(date_years: float, pools_per_week: int) -> int:
    """Return the number of pools needed to cover a weekly workload window."""
    weeks = math.ceil(max(date_years, 0.1) * 365.25 / 7)
    return weeks * pools_per_week


def _weekly_run_date(
    *,
    item_index: int,
    date_start: date,
    pools_per_week: int,
) -> datetime:
    """Place synthetic pools into week buckets at a realistic lab cadence.

    Example: with 5 pools/week, each complete week receives five dated pools.
    This is more realistic than spreading one pool every few days when the lab
    usually processes several pools in the same week.
    """
    safe_per_week = max(pools_per_week, 1)
    week_index = item_index // safe_per_week
    day_in_week = item_index % safe_per_week
    run_date = date_start + timedelta(days=week_index * 7 + day_in_week)
    return datetime.combine(run_date, datetime.min.time(), tzinfo=timezone.utc)


def _mock_run_name(rng: random.Random, idx: int, run_date: datetime) -> str:
    machine = rng.choices(["LH00575", "A00420"], weights=[90, 10], k=1)[0]
    side = rng.choice(["A", "B"])
    flowcell = f"{side}{rng.randint(22, 29)}M{idx % 10000:04d}LT1"
    return f"{run_date:%Y%m%d}_{machine}_{idx % 9999:04d}_{flowcell}"


def _mock_pool_code(suffix: int, prefix: str) -> str:
    """Return a mostly production-shaped pool code for mock TrendA data.

    The home graph uses circles for standard ``Pool_XXXX`` IDs and diamonds for
    anything else. Most mock rows should therefore be standard, with a small
    repeatable set of non-standard IDs left in place to demonstrate that legend
    behavior without overwhelming the plot.
    """
    if suffix % NON_STANDARD_POOL_EVERY == 0:
        return f"{prefix}{suffix:06d}"
    return f"Pool_{suffix % 10000:04d}"


def _mock_reagent_kit(suffix: int) -> str:
    """Cycle through the real reagent families so every mock window has them."""
    return MOCK_REAGENT_KITS[(suffix - 1) % len(MOCK_REAGENT_KITS)]


def _mock_interop_summary(rng: random.Random) -> dict[str, float]:
    # Keep total reads and total cluster count fixed for load-test TrendA rows.
    # PF metrics remain independent: Reads PF is a count derived from read PF
    # rate, while Cluster Count PF is a count derived from cluster PF rate.
    reads = MOCK_TOTAL_READS
    cluster_count = MOCK_TOTAL_CLUSTER_COUNT
    percent_read_pf = rng.uniform(80.5, 86.5)
    percent_cluster_pf = rng.uniform(78.5, 87.5)
    reads_pf = reads * percent_read_pf / 100.0
    cluster_count_pf = cluster_count * percent_cluster_pf / 100.0
    yield_g = rng.uniform(505.0, 775.0)
    return {
        "cluster_count": cluster_count,
        "cluster_count_pf": cluster_count_pf,
        "error_rate": rng.uniform(0.115, 0.205),
        "first_cycle_intensity": rng.uniform(320.0, 520.0),
        "percent_aligned": rng.uniform(0.45, 1.25),
        "percent_gt_q30": rng.uniform(91.8, 95.4),
        "percent_occupancy_proxy": rng.uniform(96.5, 98.6),
        "percent_occupied": rng.uniform(96.5, 98.6),
        "projected_yield_g": yield_g * rng.uniform(0.98, 1.03),
        "reads": reads,
        "reads_pf": reads_pf,
        "yield_g": yield_g,
        "percent_pf": percent_read_pf,
        "percent_cluster_pf": percent_cluster_pf,
    }


def _meta_value(value: Any, source: str) -> dict[str, str]:
    return {"value": str(value), "source": source, "source_norm": source.lower()}


def _load_vpanels(db) -> dict[str, list[dict[str, Any]]]:
    rows = db.execute(
        text(
            """
            SELECT id, name, version, panel_base, vaf
            FROM mdx.vpanels
            WHERE active IS TRUE
            ORDER BY name, version
            """
        )
    ).mappings().all()
    by_base: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        base = str(row.get("panel_base") or "").strip()
        by_base.setdefault(base, []).append(dict(row))
    return by_base


def _pick_vpanel(rng: random.Random, by_base: dict[str, list[dict[str, Any]]], target_bed: str) -> dict[str, Any] | None:
    base = _canonical_panel_base(target_bed)
    choices = by_base.get(base) or []
    if not choices:
        return None
    return rng.choice(choices)


def _current_max_mock_suffix(db, prefix: str) -> int:
    pattern = f"^{re.escape(prefix)}([0-9]+)$"
    rows = db.execute(
        text(
            """
            SELECT DISTINCT p.pool_code
            FROM mdx.pools p
            LEFT JOIN mdx.runs r ON r.pool_id = p.id
            LEFT JOIN mdx.interop_run_summary irs ON irs.run_id = r.id
            LEFT JOIN mdx.samples s ON s.pool_id = p.id OR s.run_id = r.id
            WHERE p.pool_code LIKE :like_pattern
               OR (
                    p.pool_code ~ '^Pool_[0-9]{4}$'
                    AND (
                      COALESCE(irs.extras->>'mock_seed', 'false') = 'true'
                      OR COALESCE(s.metadata->>'mock_seed', 'false') = 'true'
                    )
                  )
            """
        ),
        {"like_pattern": f"{prefix}%"},
    ).scalars().all()
    max_suffix = 0
    for code in rows:
        text_code = str(code)
        match = re.match(pattern, text_code)
        if not match:
            match = re.match(r"^Pool_([0-9]{4})$", text_code)
        if match:
            max_suffix = max(max_suffix, int(match.group(1)))
    return max_suffix


def reset_mock_pools(prefix: str) -> dict[str, int]:
    """Delete rows created by this mock-data script.

    The first version of this seed used Pool_MOCK IDs. Newer mock rows use mostly
    normal Pool_XXXX IDs, so deletion is based on explicit mock markers rather
    than only on the pool-code shape. This avoids deleting real Pool_XXXX data.
    """
    deleted: dict[str, int] = {}

    with session_scope() as db:
        params = {
            "prefix_like": f"{prefix}%",
            "mock_note": "Synthetic load-test data generated by scripts.seed_mock_pools",
            "mock_hash_like": "mock-%",
        }

        mock_ids = db.execute(
            text(
                """
                WITH mock_runs AS (
                    SELECT DISTINCT r.id
                    FROM mdx.runs r
                    LEFT JOIN mdx.pools p ON p.id = r.pool_id
                    LEFT JOIN mdx.interop_run_summary irs ON irs.run_id = r.id
                    LEFT JOIN mdx.samples s ON s.run_id = r.id
                    WHERE p.pool_code LIKE :prefix_like
                       OR COALESCE(irs.extras->>'mock_seed', 'false') = 'true'
                       OR COALESCE(s.metadata->>'mock_seed', 'false') = 'true'
                ),
                mock_samples AS (
                    SELECT DISTINCT s.id
                    FROM mdx.samples s
                    LEFT JOIN mdx.pools p ON p.id = s.pool_id
                    WHERE s.run_id IN (SELECT id FROM mock_runs)
                       OR p.pool_code LIKE :prefix_like
                       OR COALESCE(s.metadata->>'mock_seed', 'false') = 'true'
                ),
                mock_pools AS (
                    SELECT DISTINCT p.id
                    FROM mdx.pools p
                    LEFT JOIN mdx.runs r ON r.pool_id = p.id
                    LEFT JOIN mdx.samples s ON s.pool_id = p.id
                    WHERE p.pool_code LIKE :prefix_like
                       OR r.id IN (SELECT id FROM mock_runs)
                       OR s.id IN (SELECT id FROM mock_samples)
                ),
                mock_imports AS (
                    SELECT DISTINCT mi.id
                    FROM mdx.mqc_imports mi
                    WHERE mi.source_hash LIKE :mock_hash_like
                       OR mi.notes = :mock_note
                )
                SELECT
                  COALESCE((SELECT array_agg(id) FROM mock_runs), ARRAY[]::bigint[]) AS run_ids,
                  COALESCE((SELECT array_agg(id) FROM mock_samples), ARRAY[]::bigint[]) AS sample_ids,
                  COALESCE((SELECT array_agg(id) FROM mock_pools), ARRAY[]::bigint[]) AS pool_ids,
                  COALESCE((SELECT array_agg(id) FROM mock_imports), ARRAY[]::bigint[]) AS import_ids
                """
            ),
            params,
        ).mappings().one()

        run_ids = list(mock_ids["run_ids"] or [])
        sample_ids = list(mock_ids["sample_ids"] or [])
        pool_ids = list(mock_ids["pool_ids"] or [])
        import_ids = list(mock_ids["import_ids"] or [])

        delete_steps = [
            (
                "qc_coverage_metrics",
                "DELETE FROM mdx.qc_coverage_metrics WHERE sample_id = ANY(:sample_ids) OR run_id = ANY(:run_ids)",
            ),
            (
                "mqc_general_stats",
                "DELETE FROM mdx.mqc_general_stats WHERE sample_id = ANY(:sample_ids) OR run_id = ANY(:run_ids) OR import_id = ANY(:import_ids)",
            ),
            (
                "mqc_sample_map",
                "DELETE FROM mdx.mqc_sample_map WHERE sample_id = ANY(:sample_ids) OR import_id = ANY(:import_ids)",
            ),
            (
                "mqc_multiqc_data",
                "DELETE FROM mdx.mqc_multiqc_data WHERE import_id = ANY(:import_ids)",
            ),
            (
                "mqc_imports",
                "DELETE FROM mdx.mqc_imports WHERE id = ANY(:import_ids)",
            ),
            (
                "interop_lane_metrics",
                "DELETE FROM mdx.interop_lane_metrics WHERE run_id = ANY(:run_ids) OR COALESCE(extras->>'mock_seed', 'false') = 'true'",
            ),
            (
                "interop_run_summary",
                "DELETE FROM mdx.interop_run_summary WHERE run_id = ANY(:run_ids) OR COALESCE(extras->>'mock_seed', 'false') = 'true'",
            ),
            (
                "samples",
                "DELETE FROM mdx.samples WHERE id = ANY(:sample_ids)",
            ),
            (
                "runs",
                "DELETE FROM mdx.runs WHERE id = ANY(:run_ids)",
            ),
            (
                "pools",
                "DELETE FROM mdx.pools WHERE id = ANY(:pool_ids)",
            ),
        ]

        delete_params = {
            "run_ids": run_ids,
            "sample_ids": sample_ids,
            "pool_ids": pool_ids,
            "import_ids": import_ids,
        }
        for key, sql in delete_steps:
            result = db.execute(text(sql), delete_params)
            deleted[key] = int(result.rowcount or 0)

    return deleted


def seed_mock_pools(
    *,
    pools_to_create: int,
    prefix: str,
    seed: int,
    batch_size: int,
    date_start: date,
    date_years: float,
    pools_per_week: int,
) -> dict[str, int]:
    rng = random.Random(seed)
    metadata = MetaData()
    pools_t = Table("pools", metadata, schema="mdx", autoload_with=engine)
    runs_t = Table("runs", metadata, schema="mdx", autoload_with=engine)
    samples_t = Table("samples", metadata, schema="mdx", autoload_with=engine)
    interop_t = Table("interop_run_summary", metadata, schema="mdx", autoload_with=engine)
    lane_t = Table("interop_lane_metrics", metadata, schema="mdx", autoload_with=engine)
    coverage_t = Table("qc_coverage_metrics", metadata, schema="mdx", autoload_with=engine)
    mqc_imports_t = Table("mqc_imports", metadata, schema="mdx", autoload_with=engine)
    mqc_general_t = Table("mqc_general_stats", metadata, schema="mdx", autoload_with=engine)

    totals = {"pools": 0, "runs": 0, "samples": 0, "coverage": 0, "mqc_general_stats": 0}

    with session_scope() as db:
        vpanels_by_base = _load_vpanels(db)
        start_suffix = _current_max_mock_suffix(db, prefix) + 1

        for batch_start in range(0, pools_to_create, batch_size):
            batch_count = min(batch_size, pools_to_create - batch_start)
            pool_rows: list[dict[str, Any]] = []
            pool_plans: list[dict[str, Any]] = []

            for offset in range(batch_count):
                suffix = start_suffix + batch_start + offset
                pool_code = _mock_pool_code(suffix, prefix)
                pipeline = _weighted_choice(rng, PIPELINE_WEIGHTS)
                status = _weighted_choice(rng, STATUS_WEIGHTS)
                run_date = _weekly_run_date(
                    item_index=batch_start + offset,
                    date_start=date_start,
                    pools_per_week=pools_per_week,
                )
                run_name = _mock_run_name(rng, suffix, run_date)
                sample_count = _sample_count_for_pipeline(rng, pipeline)
                pool_rows.append(
                    {
                        "pool_code": pool_code,
                        "name": pool_code,
                        "status": status,
                        "pipeline": pipeline,
                        "run_folder_id": run_name,
                        "created_at": run_date,
                    }
                )
                pool_plans.append(
                    {
                        "pool_code": pool_code,
                        "suffix": suffix,
                        "pipeline": pipeline,
                        "status": status,
                        "run_date": run_date,
                        "run_name": run_name,
                        "sample_count": sample_count,
                    }
                )

            pool_result = db.execute(
                insert(pools_t)
                .values(pool_rows)
                .on_conflict_do_nothing(index_elements=["pool_code"])
                .returning(pools_t.c.id, pools_t.c.pool_code)
            ).mappings().all()
            pool_ids = {row["pool_code"]: int(row["id"]) for row in pool_result}

            run_rows: list[dict[str, Any]] = []
            for plan in pool_plans:
                pool_id = pool_ids.get(plan["pool_code"])
                if not pool_id:
                    continue
                run_rows.append(
                    {
                        "run_name": plan["run_name"],
                        "set_up_date": plan["run_date"],
                        "pool_id": pool_id,
                        "pipeline": plan["pipeline"],
                        "analysed": True,
                    }
                )

            run_result = db.execute(
                insert(runs_t)
                .values(run_rows)
                .on_conflict_do_nothing(index_elements=["run_name"])
                .returning(runs_t.c.id, runs_t.c.run_name, runs_t.c.pool_id)
            ).mappings().all()
            run_ids = {row["run_name"]: int(row["id"]) for row in run_result}

            interop_rows: list[dict[str, Any]] = []
            lane_rows: list[dict[str, Any]] = []
            sample_rows: list[dict[str, Any]] = []
            mqc_import_rows: list[dict[str, Any]] = []

            for plan in pool_plans:
                pool_id = pool_ids.get(plan["pool_code"])
                run_id = run_ids.get(plan["run_name"])
                if not pool_id or not run_id:
                    continue

                metrics = _mock_interop_summary(rng)
                extras = {
                    "percent_pf": metrics["percent_pf"],
                    "percent_occupied_lower_limit": metrics["percent_occupied"] - rng.uniform(0.05, 0.25),
                    "percent_occupied_upper_limit": metrics["percent_occupied"] + rng.uniform(0.05, 0.25),
                    "side": plan["run_name"].split("_")[-1][0],
                    "mock_seed": True,
                }
                reagent_kit = _mock_reagent_kit(int(plan["suffix"]))
                interop_rows.append(
                    {
                        "run_id": run_id,
                        "run_folder": plan["run_name"],
                        "cluster_count": metrics["cluster_count"],
                        "cluster_count_pf": metrics["cluster_count_pf"],
                        "error_rate": metrics["error_rate"],
                        "first_cycle_intensity": metrics["first_cycle_intensity"],
                        "percent_aligned": metrics["percent_aligned"],
                        "percent_gt_q30": metrics["percent_gt_q30"],
                        "percent_occupancy_proxy": metrics["percent_occupancy_proxy"],
                        "percent_occupied": metrics["percent_occupied"],
                        "projected_yield_g": metrics["projected_yield_g"],
                        "reads": metrics["reads"],
                        "reads_pf": metrics["reads_pf"],
                        "yield_g": metrics["yield_g"],
                        "reagent_kit": reagent_kit,
                        "extras": extras,
                        "created_at": plan["run_date"] + timedelta(hours=18),
                    }
                )

                for lane in range(1, 5):
                    lane_factor = rng.uniform(0.96, 1.04)
                    lane_rows.append(
                        {
                            "run_id": run_id,
                            "run_folder": plan["run_name"],
                            "lane": lane,
                            "cluster_count": metrics["cluster_count"] / 4 * lane_factor,
                            "cluster_count_pf": metrics["cluster_count_pf"] / 4 * lane_factor,
                            "error_rate": metrics["error_rate"] * rng.uniform(0.9, 1.1),
                            "first_cycle_intensity": metrics["first_cycle_intensity"] * rng.uniform(0.96, 1.04),
                            "percent_aligned": metrics["percent_aligned"] * rng.uniform(0.95, 1.05),
                            "percent_gt_q30": metrics["percent_gt_q30"] * rng.uniform(0.995, 1.005),
                            "percent_occupancy_proxy": metrics["percent_occupancy_proxy"] * rng.uniform(0.995, 1.005),
                            "percent_occupied": metrics["percent_occupied"] * rng.uniform(0.995, 1.005),
                            "projected_yield_g": metrics["projected_yield_g"] / 4 * lane_factor,
                            "reads": metrics["reads"] / 4 * lane_factor,
                            "reads_pf": metrics["reads_pf"] / 4 * lane_factor,
                            "yield_g": metrics["yield_g"] / 4 * lane_factor,
                            "extras": {
                                "percent_pf": metrics["percent_pf"] * rng.uniform(0.98, 1.02),
                                "density": rng.uniform(185.0, 240.0),
                                "density_pf": rng.uniform(160.0, 205.0),
                                "mock_seed": True,
                            },
                            "created_at": plan["run_date"] + timedelta(hours=18),
                        }
                    )

                mqc_import_rows.append(
                    {
                        "source_name": f"{plan['pool_code']}.mock.multiqc",
                        "source_hash": f"mock-{plan['pool_code']}",
                        "multiqc_version": "mock",
                        "notes": "Synthetic load-test data generated by scripts.seed_mock_pools",
                        "imported_at": plan["run_date"] + timedelta(hours=20),
                    }
                )

                for sample_number in range(1, int(plan["sample_count"]) + 1):
                    target_bed = _target_bed_for_pipeline(rng, plan["pipeline"])
                    vpanel = _pick_vpanel(rng, vpanels_by_base, target_bed)
                    sample_token = f"MOCK{pool_id:06d}-{sample_number:03d}"
                    tumour_content = None if plan["pipeline"] == "Germline" else round(rng.uniform(8.0, 92.0), 2)
                    metadata = {
                        "index": _meta_value(f"ATCG{rng.randint(1000, 9999)}", "index"),
                        "index2": _meta_value(f"CGTA{rng.randint(1000, 9999)}", "index2"),
                        "index_id": _meta_value(f"UDI{rng.randint(1, 384):03d}", "index_id"),
                        "date_received": _meta_value((plan["run_date"] - timedelta(days=rng.randint(1, 14))).date(), "date_received"),
                        "md_dna_qubit_concentration": _meta_value(round(rng.uniform(1.0, 85.0), 2), "md_dna_qubit_concentration"),
                        "collaborator": _meta_value(rng.choice(["RMH", "ICR", "GOSH", "Mock Lab"]), "collaborator"),
                        "lane_specific": False,
                        "lanes": [],
                        "mock_seed": True,
                    }
                    sample_rows.append(
                        {
                            "run_id": run_id,
                            "pool_id": pool_id,
                            "molecular_sample_id": sample_token,
                            "ngs_sample_name": sample_token,
                            "sample_name_t": sample_token,
                            "tumour_type": rng.choice(TUMOUR_TYPES),
                            "target_bed": target_bed,
                            "tumour_content": tumour_content,
                            "coverage": round(rng.uniform(0.78, 0.98), 2),
                            "min_freq": float(vpanel["vaf"]) if vpanel and vpanel.get("vaf") is not None else 0.05,
                            "min_alt": rng.choice([3, 5, 8, 10]),
                            "external": rng.random() < 0.06,
                            "status": "complete" if plan["status"] in {"completed", "processed"} else "processing",
                            "analysed": True,
                            "completed_at": plan["run_date"] + timedelta(days=rng.randint(1, 3)),
                            "vpanel": f"{vpanel['name']}v{vpanel['version']}" if vpanel else target_bed,
                            "vpanel_id": int(vpanel["id"]) if vpanel else None,
                            "metadata": metadata,
                            "created_at": plan["run_date"],
                            "updated_at": plan["run_date"] + timedelta(days=rng.randint(1, 3)),
                        }
                    )

            if interop_rows:
                db.execute(
                    insert(interop_t)
                    .values(interop_rows)
                    .on_conflict_do_nothing(index_elements=["run_folder"])
                )
            if lane_rows:
                db.execute(
                    insert(lane_t)
                    .values(lane_rows)
                    .on_conflict_do_nothing(index_elements=["run_folder", "lane"])
                )
            import_result = db.execute(
                insert(mqc_imports_t)
                .values(mqc_import_rows)
                .returning(mqc_imports_t.c.id, mqc_imports_t.c.source_hash)
            ).mappings().all()
            import_ids = {
                str(row["source_hash"]).replace("mock-", ""): int(row["id"])
                for row in import_result
            }

            sample_result = db.execute(
                insert(samples_t)
                .values(sample_rows)
                .returning(samples_t.c.id, samples_t.c.ngs_sample_name, samples_t.c.run_id, samples_t.c.pool_id)
            ).mappings().all()

            coverage_rows: list[dict[str, Any]] = []
            mqc_general_rows: list[dict[str, Any]] = []
            pool_code_by_id = {pool_id: code for code, pool_id in pool_ids.items()}
            for row in sample_result:
                avg_cov = rng.uniform(250.0, 1300.0)
                coverage_rows.append(
                    {
                        "sample_id": int(row["id"]),
                        "run_id": int(row["run_id"]),
                        "aligned_bases_pct": round(rng.uniform(88.0, 99.8), 2),
                        "avg_alignment_cov": round(avg_cov, 2),
                        "aligned_reads_pct": round(rng.uniform(86.0, 99.5), 2),
                    }
                )
                pool_code = pool_code_by_id.get(int(row["pool_id"]), "")
                import_id = import_ids.get(pool_code)
                if import_id:
                    mqc_general_rows.append(
                        {
                            "import_id": import_id,
                            "sample_id": int(row["id"]),
                            "run_id": int(row["run_id"]),
                            "data": {
                                "mean_coverage": round(avg_cov, 2),
                                "percent_duplicates": round(rng.uniform(2.0, 18.0), 2),
                                "mapped_reads": int(rng.uniform(16_000_000, 120_000_000)),
                                "mock_seed": True,
                            },
                        }
                    )

            if coverage_rows:
                db.execute(insert(coverage_t).values(coverage_rows))
            if mqc_general_rows:
                db.execute(insert(mqc_general_t).values(mqc_general_rows))

            totals["pools"] += len(pool_ids)
            totals["runs"] += len(run_ids)
            totals["samples"] += len(sample_result)
            totals["coverage"] += len(coverage_rows)
            totals["mqc_general_stats"] += len(mqc_general_rows)

            if totals["pools"] % max(batch_size, 1) == 0:
                print(
                    f"Seeded {totals['pools']} pools, {totals['samples']} samples...",
                    flush=True,
                )

    return totals


def main() -> None:
    parser = argparse.ArgumentParser(description="Add synthetic MarsGenLab load-test data.")
    parser.add_argument(
        "--pools",
        type=int,
        default=None,
        help="Number of mock pools to add. Defaults to --pools-per-week across --date-years.",
    )
    parser.add_argument("--prefix", default="Pool_MOCK", help="Prefix used only for the few non-standard synthetic pool IDs.")
    parser.add_argument("--seed", type=int, default=20260619, help="Random seed for reproducible data.")
    parser.add_argument("--batch-size", type=int, default=25, help="Pools inserted per transaction batch.")
    parser.add_argument(
        "--date-start",
        type=_parse_iso_date,
        default=None,
        help="First synthetic run date, YYYY-MM-DD. Defaults to half the date window before today.",
    )
    parser.add_argument(
        "--date-years",
        type=float,
        default=10.0,
        help="Number of years to spread synthetic run dates across.",
    )
    parser.add_argument(
        "--pools-per-week",
        type=int,
        default=DEFAULT_POOLS_PER_WEEK,
        help="Realistic lab throughput used when assigning synthetic run dates.",
    )
    parser.add_argument(
        "--reset-mock-data",
        action="store_true",
        help="Delete existing rows created by this mock seeder before inserting new mock data.",
    )
    args = parser.parse_args()

    if args.pools is not None and args.pools <= 0:
        raise SystemExit("--pools must be positive")
    if args.batch_size <= 0:
        raise SystemExit("--batch-size must be positive")
    if args.date_years <= 0:
        raise SystemExit("--date-years must be positive")
    if args.pools_per_week <= 0:
        raise SystemExit("--pools-per-week must be positive")

    date_start = args.date_start or _default_date_start(args.date_years)
    pools_to_create = args.pools or _pool_count_for_weekly_window(
        args.date_years,
        args.pools_per_week,
    )

    deleted = reset_mock_pools(args.prefix) if args.reset_mock_data else {}
    totals = seed_mock_pools(
        pools_to_create=pools_to_create,
        prefix=args.prefix,
        seed=args.seed,
        batch_size=args.batch_size,
        date_start=date_start,
        date_years=args.date_years,
        pools_per_week=args.pools_per_week,
    )
    print(json.dumps({"deleted": deleted, "inserted": totals}, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
