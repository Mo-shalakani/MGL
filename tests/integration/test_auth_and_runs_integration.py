from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import text

from app.security.passwords import hash_password


pytestmark = pytest.mark.integration


def test_login_success_uses_real_sql_query(integration_client, db_session) -> None:
    email = f"integration-user-{uuid.uuid4().hex[:8]}@example.com"
    password = "integration-pass-123"
    password_hash = hash_password(password)

    user_id = db_session.execute(
        text(
            """
            INSERT INTO mdx.users (email, first_name, last_name, is_admin, is_anonymous, password_hash)
            VALUES (:email, 'Integration', 'Tester', FALSE, FALSE, :ph)
            RETURNING id
            """
        ),
        {"email": email, "ph": password_hash},
    ).scalar_one()
    db_session.commit()

    try:
        integration_client.cookies.set("csrf_token", "match")
        resp = integration_client.post(
            "/login",
            data={"email": email, "password": password, "csrf_token": "match"},
            follow_redirects=False,
        )
        assert resp.status_code == 302
        assert resp.headers["location"].endswith("/")
    finally:
        db_session.execute(text("DELETE FROM mdx.users WHERE id = :id"), {"id": user_id})
        db_session.commit()


def test_api_runs_list_returns_rows_from_real_database(integration_client, db_session) -> None:
    pool_code = f"Pool_INT_{uuid.uuid4().hex[:8]}"
    run_name = f"RUN_INT_{uuid.uuid4().hex[:10]}"

    pool_id = db_session.execute(
        text("INSERT INTO mdx.pools (pool_code, name) VALUES (:c, :n) RETURNING id"),
        {"c": pool_code, "n": pool_code},
    ).scalar_one()
    run_id = db_session.execute(
        text(
            """
            INSERT INTO mdx.runs (run_name, set_up_date, pool_id, pipeline, panel_id, analysed)
            VALUES (:r, NOW(), :pid, 'integration', NULL, TRUE)
            RETURNING id
            """
        ),
        {"r": run_name, "pid": pool_id},
    ).scalar_one()
    db_session.commit()

    try:
        resp = integration_client.get(
            "/api/runs",
            headers={"X-API-Key": os.getenv("API_KEY", "integration-test-api-key")},
            params={"q": run_name},
        )
        assert resp.status_code == 200
        payload = resp.json()
        assert isinstance(payload, list)
        assert any(item.get("run_name") == run_name for item in payload)
    finally:
        db_session.execute(text("DELETE FROM mdx.runs WHERE id = :id"), {"id": run_id})
        db_session.execute(text("DELETE FROM mdx.pools WHERE id = :id"), {"id": pool_id})
        db_session.commit()


def test_api_runs_rejects_bad_api_key(integration_client) -> None:
    resp = integration_client.get("/api/runs", headers={"X-API-Key": "wrong-key"})
    assert resp.status_code == 401
    assert resp.json().get("detail") == "Invalid API key"
