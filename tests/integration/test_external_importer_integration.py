from __future__ import annotations

import json
import os
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from app.services import external_importer


pytestmark = pytest.mark.integration


def _insert_pool_run_sample(db_session):
    pool_code = f"Pool_INT_EXT_{uuid.uuid4().hex[:8]}"
    run_name = f"RUN_INT_EXT_{uuid.uuid4().hex[:10]}"
    msid = f"MSID_INT_{uuid.uuid4().hex[:8]}"

    pool_id = db_session.execute(
        text(
            """
            INSERT INTO mdx.pools (pool_code, name, status, pipeline)
            VALUES (:code, :name, 'completed'::mdx.pool_status, 'somatic')
            RETURNING id
            """
        ),
        {"code": pool_code, "name": pool_code},
    ).scalar_one()

    run_id = db_session.execute(
        text(
            """
            INSERT INTO mdx.runs (run_name, set_up_date, pool_id, pipeline, panel_id, analysed)
            VALUES (:run_name, NOW(), :pool_id, 'somatic', NULL, TRUE)
            RETURNING id
            """
        ),
        {"run_name": run_name, "pool_id": pool_id},
    ).scalar_one()

    sample_id = db_session.execute(
        text(
            """
            INSERT INTO mdx.samples (
                run_id, pool_id, molecular_sample_id, ngs_sample_name, sample_name_t,
                target_bed, analysed, metadata
            )
            VALUES (:run_id, :pool_id, :msid, :ngs, :ngs, 'RMH200Solid.v3.0', TRUE, '{}'::jsonb)
            RETURNING id
            """
        ),
        {"run_id": run_id, "pool_id": pool_id, "msid": msid, "ngs": msid},
    ).scalar_one()

    db_session.commit()
    return {
        "pool_id": int(pool_id),
        "pool_code": pool_code,
        "run_id": int(run_id),
        "run_name": run_name,
        "sample_id": int(sample_id),
        "sample_msid": msid,
    }


def _cleanup_pool_run_sample(db_session, ids: dict[str, int | str]) -> None:
    pool_id = int(ids["pool_id"])
    run_id = int(ids["run_id"])
    sample_id = int(ids["sample_id"])
    db_session.execute(text("DELETE FROM mdx.samples WHERE id=:id"), {"id": sample_id})
    db_session.execute(text("DELETE FROM mdx.runs WHERE id=:id"), {"id": run_id})
    db_session.execute(text("DELETE FROM mdx.audit_logs WHERE entity_type='pool' AND entity_id=:id"), {"id": pool_id})
    db_session.execute(text("DELETE FROM mdx.pools WHERE id=:id"), {"id": pool_id})
    db_session.commit()


def _resolve_existing_pool_for_contract(db_session, pool_code: str) -> dict[str, int | str]:
    pool_row = db_session.execute(
        text(
            """
            SELECT id, pool_code
            FROM mdx.pools
            WHERE pool_code = :code
            LIMIT 1
            """
        ),
        {"code": pool_code},
    ).mappings().first()
    if not pool_row:
        pytest.fail(f"Contract pool not found in restored dataset: {pool_code}")

    pool_id = int(pool_row["id"])
    run_name = db_session.execute(
        text(
            """
            SELECT run_name
            FROM mdx.runs
            WHERE pool_id = :pid
            ORDER BY set_up_date DESC NULLS LAST, id DESC
            LIMIT 1
            """
        ),
        {"pid": pool_id},
    ).scalar()
    if not run_name:
        pytest.fail(f"Contract pool has no runs: {pool_code}")

    sample_count = int(
        db_session.execute(
            text("SELECT COUNT(*) FROM mdx.samples WHERE pool_id = :pid"),
            {"pid": pool_id},
        ).scalar_one()
    )
    if sample_count == 0:
        pytest.fail(f"Contract pool has no samples: {pool_code}")

    # External API currently requires vpanel in sample payload.
    vpanel_present = int(
        db_session.execute(
            text(
                """
                SELECT COUNT(*)
                FROM mdx.samples
                WHERE pool_id = :pid
                  AND (
                        (vpanel IS NOT NULL AND btrim(vpanel) <> '')
                     OR vpanel_id IS NOT NULL
                  )
                """
            ),
            {"pid": pool_id},
        ).scalar_one()
    )
    if vpanel_present == 0:
        pytest.fail(
            f"Contract pool has no vpanel values (required by external API): {pool_code}"
        )

    return {
        "pool_id": pool_id,
        "pool_code": str(pool_row["pool_code"]),
        "run_name": str(run_name),
    }


def test_external_importer_dry_run_with_mocked_external_uses_real_db_data(
    db_session,
    integration_sessionmaker,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    ids = _insert_pool_run_sample(db_session)
    calls: list[tuple[str, dict]] = []

    class _FakeResponse:
        def __init__(self, status_code: int, payload: dict):
            self.status_code = status_code
            self._payload = payload
            self.content = b"1"
            self.text = json.dumps(payload)

        def json(self):
            return self._payload

        def raise_for_status(self):
            if self.status_code >= 400:
                raise RuntimeError(f"HTTP {self.status_code}")

    def _fake_post(url, **kwargs):
        calls.append((str(url), kwargs))
        # In app dry-run mode, importer still logs in, but should not POST add_new_run.
        if str(url).endswith("/login"):
            return _FakeResponse(200, {"token": "fake-token"})
        raise AssertionError(f"Unexpected external call in dry-run path: {url}")

    settings = SimpleNamespace(
        report_formatter_root=str(tmp_path),
        external_api_base_url="https://example.test",
        external_api_username="user",
        external_api_password="pass",
        external_api_timeout_seconds=5,
        external_api_dry_run=True,
        external_panel_id=11,
        external_analysed_value=1000,
        germline_import_pipeline_value="fullanalysis",
        somatic_import_pipeline_value="fullanalysis",
        cfdna_import_pipeline_value="fullanalysis",
        mixed_import_pipeline_value="fullanalysis",
    )

    monkeypatch.setattr(external_importer, "SessionLocal", integration_sessionmaker)
    monkeypatch.setattr(external_importer, "get_settings", lambda: settings)
    monkeypatch.setattr(external_importer.requests, "post", _fake_post)

    try:
        result = external_importer.import_somatic_for_pool(ids["pool_id"], ids["pool_code"], user_id=1)
        assert result.ok is True
        assert result.samples_total == 1
        assert result.file_path is not None
        assert Path(result.file_path).exists()

        payload = json.loads(Path(result.file_path).read_text(encoding="utf-8"))
        assert payload["run_name"] == ids["run_name"]
        assert payload["ngs_pool_id"] == ids["pool_code"]
        assert payload["pipeline"] == "fullanalysis"
        assert len(payload["samples"]) == 1
        assert payload["samples"][0]["molecular_sample_id"] == ids["sample_msid"]
        assert payload["samples"][0]["target_bed"] == "RMH200Solidv3"

        assert len(calls) == 1
        assert calls[0][0].endswith("/login")

        action_counts = dict(
            db_session.execute(
                text(
                    """
                    SELECT action, COUNT(*)::int AS n
                    FROM mdx.audit_logs
                    WHERE entity_type='pool' AND entity_id=:pid
                      AND action IN ('somatic_import_start', 'somatic_import_plan', 'somatic_import_dry_run')
                    GROUP BY action
                    """
                ),
                {"pid": ids["pool_id"]},
            ).all()
        )
        assert action_counts.get("somatic_import_start", 0) >= 1
        assert action_counts.get("somatic_import_plan", 0) >= 1
        assert action_counts.get("somatic_import_dry_run", 0) >= 1

        sample_status = db_session.execute(
            text("SELECT status::text FROM mdx.samples WHERE id=:id"),
            {"id": ids["sample_id"]},
        ).scalar_one()
        assert sample_status != "imported"
        assert sample_status != "error"
    finally:
        _cleanup_pool_run_sample(db_session, ids)


@pytest.mark.live_contract
def test_external_importer_live_contract_dry_run_mode(
    db_session,
    integration_sessionmaker,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    if os.getenv("RUN_EXTERNAL_CONTRACT", "").strip() != "1":
        pytest.skip("Set RUN_EXTERNAL_CONTRACT=1 to run live external contract test.")

    base_url = os.getenv("EXTERNAL_API_BASE_URL", "").strip()
    username = os.getenv("EXTERNAL_API_USER", "").strip()
    password = os.getenv("EXTERNAL_API_PASSWORD", "").strip()

    if not base_url or not username or not password:
        pytest.skip("EXTERNAL_API_BASE_URL/EXTERNAL_API_USER/EXTERNAL_API_PASSWORD must be set.")

    # Safety gate: require explicit acknowledgement that external side is dry-run configured.
    if os.getenv("EXTERNAL_CONTRACT_ASSUME_DRY_RUN", "").strip() != "1":
        pytest.skip("Set EXTERNAL_CONTRACT_ASSUME_DRY_RUN=1 only after confirming external API dry-run is enabled.")

    # Additional guardrail to avoid accidental production target.
    if ("test" not in base_url.lower()) and (os.getenv("ALLOW_NON_TEST_EXTERNAL", "").strip() != "1"):
        pytest.skip("Base URL does not look like test; set ALLOW_NON_TEST_EXTERNAL=1 to override.")

    contract_pool_code = os.getenv("EXTERNAL_CONTRACT_POOL_CODE", "Pool_20260002").strip() or "Pool_20260002"
    ids = _resolve_existing_pool_for_contract(db_session, contract_pool_code)
    settings = SimpleNamespace(
        report_formatter_root=str(tmp_path),
        external_api_base_url=base_url,
        external_api_username=username,
        external_api_password=password,
        external_api_timeout_seconds=int(os.getenv("EXTERNAL_API_TIMEOUT_SECONDS", "20")),
        # Keep app-local dry-run disabled so we do call external API.
        external_api_dry_run=False,
        # Request external API dry-run explicitly via ?dry_run=true.
        external_api_call_with_dry_run=True,
        external_panel_id=int(os.getenv("EXTERNAL_PANEL_ID", "11")),
        external_analysed_value=int(os.getenv("EXTERNAL_ANALYSED_VALUE", "1000")),
        germline_import_pipeline_value=os.getenv("GERMLINE_IMPORT_PIPELINE_VALUE", "fullanalysis"),
        somatic_import_pipeline_value=os.getenv("SOMATIC_IMPORT_PIPELINE_VALUE", "fullanalysis"),
        cfdna_import_pipeline_value=os.getenv("CFDNA_IMPORT_PIPELINE_VALUE", "fullanalysis"),
        mixed_import_pipeline_value=os.getenv("MIXED_IMPORT_PIPELINE_VALUE", "fullanalysis"),
    )

    monkeypatch.setattr(external_importer, "SessionLocal", integration_sessionmaker)
    monkeypatch.setattr(external_importer, "get_settings", lambda: settings)

    result = external_importer.import_somatic_for_pool(ids["pool_id"], ids["pool_code"], user_id=1)

    summary = db_session.execute(
        text(
            """
            SELECT details
            FROM mdx.audit_logs
            WHERE entity_type='pool'
              AND entity_id=:pid
              AND action='somatic_import_summary'
            ORDER BY created_at DESC
            LIMIT 1
            """
        ),
        {"pid": ids["pool_id"]},
    ).mappings().first()
    assert summary is not None
    details = summary["details"] if isinstance(summary["details"], dict) else {}

    if not result.ok:
        pretty_details = json.dumps(details, indent=2, sort_keys=True, default=str)
        pytest.fail(
            "Live external contract call failed.\n"
            f"Pool code: {ids['pool_code']}\n"
            f"Importer result error: {result.error}\n"
            f"External summary details:\n{pretty_details}"
        )

    # The safe expectation for this live contract is external dry-run => HTTP 200.
    # If this returns 201, external side likely committed changes.
    assert int(details.get("status", 0)) == 200
    assert str(details.get("status_mode")) == "dry_run"
