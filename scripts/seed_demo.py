"""
Seed script to create an admin user and demo data.

Teaching note:
- Run after `alembic upgrade head`.
- Idempotent inserts (will not duplicate on re-run) using ON CONFLICT.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone

from sqlalchemy import create_engine, text

# Read DATABASE_URL or fallback to a sensible default
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql+psycopg://postgres:postgres@localhost:5432/mdx")

engine = create_engine(
    DATABASE_URL,
    connect_args={"options": "-c search_path=mdx,public"},
    pool_pre_ping=True,
)


def hash_password(pw: str) -> str:
    from argon2 import PasswordHasher
    return PasswordHasher().hash(pw)


def main() -> None:
    admin_email = os.getenv("SEED_ADMIN_EMAIL", "admin@example.com")
    admin_password = os.getenv("SEED_ADMIN_PASSWORD", "admin123")

    with engine.begin() as conn:
        # Create admin user if not exists
        ph = hash_password(admin_password)
        conn.execute(
            text(
                """
                INSERT INTO users (email, first_name, last_name, is_admin, password_hash)
                VALUES (:email, 'Admin', 'User', TRUE, :ph)
                ON CONFLICT (email) DO NOTHING
                """
            ),
            {"email": admin_email, "ph": ph},
        )

        # Panel
        panel = conn.execute(
            text(
                """
                INSERT INTO panels (ngs_panel, name, ngs_panel_full_name, ngs_bed_file)
                VALUES ('PANEL01', 'Demo Panel', 'Demo Panel Full Name', '/path/to/demo.bed')
                ON CONFLICT (ngs_panel) DO NOTHING
                RETURNING id
                """
            )
        ).first()
        if panel is None:
            panel_id = conn.execute(text("SELECT id FROM panels WHERE ngs_panel = 'PANEL01'"))
            panel_id = panel_id.scalar_one()
        else:
            panel_id = panel[0]

        # Pool
        pool = conn.execute(
            text(
                """
                INSERT INTO pools (pool_code, name)
                VALUES ('POOL001', 'Demo Pool')
                ON CONFLICT (pool_code) DO NOTHING
                RETURNING id
                """
            )
        ).first()
        if pool is None:
            pool_id = conn.execute(text("SELECT id FROM pools WHERE pool_code = 'POOL001'"))
            pool_id = pool_id.scalar_one()
        else:
            pool_id = pool[0]

        # Run
        run = conn.execute(
            text(
                """
                INSERT INTO runs (run_name, set_up_date, pool_id, pipeline, panel_id, analysed)
                VALUES ('RUN001', NOW(), :pool_id, 'demo', :panel_id, TRUE)
                ON CONFLICT (run_name) DO NOTHING
                RETURNING id
                """
            ),
            {"pool_id": pool_id, "panel_id": panel_id},
        ).first()
        if run is None:
            run_id = conn.execute(text("SELECT id FROM runs WHERE run_name = 'RUN001'"))
            run_id = run_id.scalar_one()
        else:
            run_id = run[0]

        # Samples (two)
        conn.execute(
            text(
                """
                INSERT INTO samples (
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
                INSERT INTO samples (
                    run_id, pool_id, molecular_sample_id, ngs_sample_name, sample_name_t,
                    tumour_type, tumour_content, coverage, status, analysed, metadata
                ) VALUES
                (:run_id, :pool_id, 'MS-0002', 'NGS-0002', 'SAMPLE-T-2', 'Breast', 30.0, 290.0, 'complete', TRUE, '{}'::jsonb)
                ON CONFLICT DO NOTHING
                """
            ),
            {"run_id": run_id, "pool_id": pool_id},
        )

    print("Seed complete. Admin:", admin_email, "Password:", admin_password)


if __name__ == "__main__":
    main()

