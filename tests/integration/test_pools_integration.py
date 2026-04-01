from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import text


pytestmark = pytest.mark.integration


def _api_key() -> str:
    return os.getenv("API_KEY", "integration-test-api-key")


def test_pool_status_patch_updates_status_and_writes_audit(integration_client, db_session) -> None:
    pool_code = f"Pool_INT_STATUS_{uuid.uuid4().hex[:8]}"
    pool_id = db_session.execute(
        text(
            """
            INSERT INTO mdx.pools (pool_code, name, status)
            VALUES (:code, :name, 'pipeline'::mdx.pool_status)
            RETURNING id
            """
        ),
        {"code": pool_code, "name": pool_code},
    ).scalar_one()
    db_session.commit()

    try:
        resp = integration_client.patch(
            f"/api/pools/{pool_code}/status",
            headers={"X-API-Key": _api_key()},
            json={"status": "completed", "reason": "integration transition"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is True
        assert body["status"] == "completed"

        new_status = db_session.execute(
            text("SELECT status::text FROM mdx.pools WHERE id = :id"),
            {"id": pool_id},
        ).scalar_one()
        assert new_status == "completed"

        audit_count = db_session.execute(
            text(
                """
                SELECT COUNT(*)
                FROM mdx.audit_logs
                WHERE entity_type = 'pool'
                  AND entity_id = :id
                  AND action = 'status_update'
                """
            ),
            {"id": pool_id},
        ).scalar_one()
        assert int(audit_count) >= 1
    finally:
        db_session.execute(text("DELETE FROM mdx.audit_logs WHERE entity_type='pool' AND entity_id=:id"), {"id": pool_id})
        db_session.execute(text("DELETE FROM mdx.pools WHERE id=:id"), {"id": pool_id})
        db_session.commit()


def test_pool_status_patch_rejects_invalid_transition(integration_client, db_session) -> None:
    pool_code = f"Pool_INT_BADTRANS_{uuid.uuid4().hex[:8]}"
    pool_id = db_session.execute(
        text(
            """
            INSERT INTO mdx.pools (pool_code, name, status)
            VALUES (:code, :name, 'sequencing'::mdx.pool_status)
            RETURNING id
            """
        ),
        {"code": pool_code, "name": pool_code},
    ).scalar_one()
    db_session.commit()

    try:
        resp = integration_client.patch(
            f"/api/pools/{pool_code}/status",
            headers={"X-API-Key": _api_key()},
            json={"status": "completed", "force": False},
        )
        assert resp.status_code == 409
        assert "Invalid transition sequencing -> completed" in resp.json().get("detail", "")

        unchanged = db_session.execute(
            text("SELECT status::text FROM mdx.pools WHERE id = :id"),
            {"id": pool_id},
        ).scalar_one()
        assert unchanged == "sequencing"
    finally:
        db_session.execute(text("DELETE FROM mdx.audit_logs WHERE entity_type='pool' AND entity_id=:id"), {"id": pool_id})
        db_session.execute(text("DELETE FROM mdx.pools WHERE id=:id"), {"id": pool_id})
        db_session.commit()


def test_pool_reset_endpoint_removes_run_and_samples(integration_client, db_session) -> None:
    pool_code = f"Pool_INT_RESET_{uuid.uuid4().hex[:8]}"
    pool_id = db_session.execute(
        text(
            """
            INSERT INTO mdx.pools (pool_code, name, status, run_folder_id, pipeline)
            VALUES (:code, :name, 'failed'::mdx.pool_status, 'RUN-FOLDER-X', 'integration')
            RETURNING id
            """
        ),
        {"code": pool_code, "name": pool_code},
    ).scalar_one()

    run_id = db_session.execute(
        text(
            """
            INSERT INTO mdx.runs (run_name, set_up_date, pool_id, pipeline, panel_id, analysed)
            VALUES (:run_name, NOW(), :pool_id, 'integration', NULL, TRUE)
            RETURNING id
            """
        ),
        {"run_name": f"RUN_INT_RESET_{uuid.uuid4().hex[:8]}", "pool_id": pool_id},
    ).scalar_one()

    sample_id = db_session.execute(
        text(
            """
            INSERT INTO mdx.samples (run_id, pool_id, molecular_sample_id, ngs_sample_name, sample_name_t, analysed, metadata)
            VALUES (:run_id, :pool_id, :msid, :ngs, :ngs, TRUE, '{}'::jsonb)
            RETURNING id
            """
        ),
        {"run_id": run_id, "pool_id": pool_id, "msid": f"MSID_{uuid.uuid4().hex[:8]}", "ngs": f"NGS_{uuid.uuid4().hex[:8]}"},
    ).scalar_one()
    db_session.commit()

    try:
        resp = integration_client.post(
            f"/api/pools/{pool_code}/reset",
            headers={"X-API-Key": _api_key()},
        )
        assert resp.status_code == 200
        assert resp.json().get("ok") is True

        sample_count = db_session.execute(
            text("SELECT COUNT(*) FROM mdx.samples WHERE pool_id=:pid"),
            {"pid": pool_id},
        ).scalar_one()
        run_count = db_session.execute(
            text("SELECT COUNT(*) FROM mdx.runs WHERE pool_id=:pid"),
            {"pid": pool_id},
        ).scalar_one()
        pool_row = db_session.execute(
            text("SELECT status::text AS status, run_folder_id, pipeline FROM mdx.pools WHERE id=:pid"),
            {"pid": pool_id},
        ).mappings().first()
        assert int(sample_count) == 0
        assert int(run_count) == 0
        assert pool_row is not None
        assert pool_row["status"] == "sequencing"
        assert pool_row["run_folder_id"] is None
        assert pool_row["pipeline"] is None
    finally:
        # Cleanup in case reset failed partially.
        db_session.execute(text("DELETE FROM mdx.samples WHERE id=:id"), {"id": sample_id})
        db_session.execute(text("DELETE FROM mdx.runs WHERE id=:id"), {"id": run_id})
        db_session.execute(text("DELETE FROM mdx.audit_logs WHERE entity_type='pool' AND entity_id=:id"), {"id": pool_id})
        db_session.execute(text("DELETE FROM mdx.pools WHERE id=:id"), {"id": pool_id})
        db_session.commit()
