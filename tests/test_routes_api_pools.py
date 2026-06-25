from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

# Keep this test unit-level and independent from optional SSH deps.
if "paramiko" not in sys.modules:
    sys.modules["paramiko"] = SimpleNamespace()

from app.routes import api_pools
from app.security import api_key as api_key_auth
from app.services import vpanel_genelist_export


class _MappingsResult:
    def __init__(self, row: dict | None, rows: list[dict] | None = None):
        self._row = row
        self._rows = rows

    def mappings(self) -> "_MappingsResult":
        return self

    def first(self) -> dict | None:
        return self._row

    def all(self) -> list[dict]:
        if self._rows is not None:
            return self._rows
        if self._row is None:
            return []
        return [self._row]


class _DummyResult:
    pass


class FakePoolDB:
    def __init__(self, *, pool_row: dict | None, sample_rows: list[dict] | None = None):
        self.pool_row = pool_row
        self.sample_rows = sample_rows or []
        self.commit_calls = 0
        self.sql_calls: list[str] = []
        self.status_updates = 0
        self.audit_inserts = 0

    def execute(self, statement, params=None):
        sql = str(statement)
        self.sql_calls.append(sql)

        if "SELECT id, status::text AS status FROM mdx.pools WHERE pool_code=:c FOR UPDATE" in sql:
            return _MappingsResult(self.pool_row)
        if "SELECT pipeline FROM mdx.pools WHERE id=:pid" in sql:
            return _MappingsResult({"pipeline": "dragen"})
        if "FROM mdx.samples s" in sql and "LEFT JOIN mdx.vpanels" in sql:
            return _MappingsResult(None, self.sample_rows)
        if "UPDATE mdx.pools SET status = CAST(:s AS mdx.pool_status) WHERE id=:pid" in sql:
            self.status_updates += 1
            return _DummyResult()
        if "INSERT INTO mdx.audit_logs" in sql:
            self.audit_inserts += 1
            return _DummyResult()

        raise AssertionError(f"Unexpected SQL in test double: {sql}")

    def commit(self) -> None:
        self.commit_calls += 1


@pytest.fixture(autouse=True)
def fixed_api_settings(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    settings = SimpleNamespace(
        api_key="unit-key",
        analysis_root=str(tmp_path / "analysis"),
        report_formatter_root=str(tmp_path / "reports"),
    )
    monkeypatch.setattr(
        api_pools,
        "get_settings",
        lambda: settings,
    )
    monkeypatch.setattr(api_key_auth, "get_settings", lambda: settings)
    monkeypatch.setattr(vpanel_genelist_export, "get_settings", lambda: settings)


def test_require_api_key_rejects_wrong_value() -> None:
    with pytest.raises(HTTPException) as exc:
        api_pools._require_api_key("bad-key")
    assert exc.value.status_code == 401
    assert "Invalid API key" in str(exc.value.detail)


def test_update_pool_status_rejects_unknown_status() -> None:
    db = FakePoolDB(pool_row={"id": 1, "status": "sequencing"})
    with pytest.raises(HTTPException) as exc:
        api_pools.update_pool_status(
            pool_code="Pool_1",
            body=api_pools.PoolStatusUpdate(status="not-real"),
            db=db,
            x_api_key="unit-key",
        )
    assert exc.value.status_code == 422


def test_update_pool_status_rejects_invalid_api_key() -> None:
    db = FakePoolDB(pool_row={"id": 1, "status": "sequencing"})
    with pytest.raises(HTTPException) as exc:
        api_pools.update_pool_status(
            pool_code="Pool_1",
            body=api_pools.PoolStatusUpdate(status="failed"),
            db=db,
            x_api_key="wrong-key",
        )
    assert exc.value.status_code == 401
    assert db.commit_calls == 0


def test_update_pool_status_returns_404_when_pool_missing() -> None:
    db = FakePoolDB(pool_row=None)
    with pytest.raises(HTTPException) as exc:
        api_pools.update_pool_status(
            pool_code="Pool_404",
            body=api_pools.PoolStatusUpdate(status="failed"),
            db=db,
            x_api_key="unit-key",
        )
    assert exc.value.status_code == 404


def test_update_pool_status_blocks_invalid_transition_without_force() -> None:
    db = FakePoolDB(pool_row={"id": 1, "status": "sequencing"})
    with pytest.raises(HTTPException) as exc:
        api_pools.update_pool_status(
            pool_code="Pool_1",
            body=api_pools.PoolStatusUpdate(status="completed", force=False),
            db=db,
            x_api_key="unit-key",
        )
    assert exc.value.status_code == 409
    assert db.status_updates == 0
    assert db.commit_calls == 0


def test_update_pool_status_allows_forced_transition() -> None:
    db = FakePoolDB(pool_row={"id": 1, "status": "sequencing"})
    result = api_pools.update_pool_status(
        pool_code="Pool_1",
        body=api_pools.PoolStatusUpdate(status="completed", force=True, reason="manual override"),
        db=db,
        x_api_key="unit-key",
    )
    assert result["ok"] is True
    assert result["status"] == "completed"
    assert db.status_updates == 1
    assert db.audit_inserts >= 1
    assert db.commit_calls == 1


def test_update_pool_status_idempotent_still_audits() -> None:
    db = FakePoolDB(pool_row={"id": 1, "status": "failed"})
    result = api_pools.update_pool_status(
        pool_code="Pool_1",
        body=api_pools.PoolStatusUpdate(status="failed"),
        db=db,
        x_api_key="unit-key",
    )
    assert result["ok"] is True
    assert db.status_updates == 0
    assert db.audit_inserts >= 1
    assert db.commit_calls == 1


def test_update_pool_status_pipeline_idempotent_does_not_resubmit(monkeypatch: pytest.MonkeyPatch) -> None:
    db = FakePoolDB(pool_row={"id": 1, "status": "pipeline"})
    calls = {"n": 0}

    def _fake_submit(pool_code: str, pipeline_type=None):
        calls["n"] += 1
        return {"ok": True}

    monkeypatch.setattr(api_pools, "submit_pool_script", _fake_submit)

    result = api_pools.update_pool_status(
        pool_code="Pool_1",
        body=api_pools.PoolStatusUpdate(status="pipeline"),
        db=db,
        x_api_key="unit-key",
    )

    assert result["ok"] is True
    assert calls["n"] == 0


def test_update_pool_status_skips_submit_when_pool_job_already_running(monkeypatch: pytest.MonkeyPatch) -> None:
    db = FakePoolDB(pool_row={"id": 1, "status": "sequencing"})
    calls = {"n": 0}

    def _fake_submit(pool_code: str, pipeline_type=None):
        calls["n"] += 1
        return {"ok": True}

    monkeypatch.setattr(api_pools, "submit_pool_script", _fake_submit)
    monkeypatch.setattr(api_pools, "remote_exec", lambda cmd: {"ok": True, "stdout": "Pool_1_job\nother"})
    monkeypatch.setattr(
        api_pools,
        "get_settings",
        lambda: SimpleNamespace(
            api_key="unit-key",
            analysis_root="/tmp/analysis",
            report_formatter_root="/tmp/reports",
        ),
    )

    result = api_pools.update_pool_status(
        pool_code="Pool_1",
        body=api_pools.PoolStatusUpdate(status="pipeline"),
        db=db,
        x_api_key="unit-key",
    )

    assert result["ok"] is True
    assert result["remote_submission"]["reason"] == "job_already_running"
    assert calls["n"] == 0


def test_update_pool_status_exports_vpanel_genelists_to_both_roots(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    sample_rows = [
        {
            "id": 11,
            "molecular_sample_id": "MS11",
            "ngs_sample_name": "NGS11",
            "vpanel_text": "Legacy Panel",
            "vp_name": "Legacy Panel",
            "vp_version": "1.0",
            "vp_genes": ["BRCA1", "TP53"],
        }
    ]
    db = FakePoolDB(pool_row={"id": 1, "status": "sequencing"}, sample_rows=sample_rows)
    monkeypatch.setattr(api_pools, "remote_exec", lambda cmd: {"ok": True, "stdout": ""})
    monkeypatch.setattr(api_pools, "submit_pool_script", lambda pool_code, pipeline_type=None: {"ok": True})

    result = api_pools.update_pool_status(
        pool_code="Pool_1",
        body=api_pools.PoolStatusUpdate(status="pipeline"),
        db=db,
        x_api_key="unit-key",
    )

    assert result["ok"] is True
    assert db.commit_calls == 1

    analysis_lower = tmp_path / "analysis" / "Pool_1" / "vPanels" / "MS11.LegacyPanelv1.0.genelist"
    analysis_upper = tmp_path / "analysis" / "Pool_1" / "vPanels" / "MS11.LegacyPanelV1.0.genelist"
    report_lower = tmp_path / "reports" / "001.reports" / "Pool_1" / "vPanels" / "MS11.LegacyPanelv1.0.genelist"
    report_upper = tmp_path / "reports" / "001.reports" / "Pool_1" / "vPanels" / "MS11.LegacyPanelV1.0.genelist"

    assert analysis_lower.exists()
    assert analysis_upper.exists()
    assert report_lower.exists()
    assert report_upper.exists()
    assert analysis_lower.read_text(encoding="utf-8") == "BRCA1\nTP53\n"
    assert analysis_upper.read_text(encoding="utf-8") == "BRCA1\nTP53\n"
    assert report_lower.read_text(encoding="utf-8") == "BRCA1\nTP53\n"
    assert report_upper.read_text(encoding="utf-8") == "BRCA1\nTP53\n"


def test_update_pool_status_exports_rmh200solidhrd_without_version_suffix(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    sample_rows = [
        {
            "id": 12,
            "molecular_sample_id": "26SP152M0054-510311771-T",
            "ngs_sample_name": "NGS12",
            "vpanel_text": "RMH200SolidHRDv1.0",
            "vp_name": "RMH200SolidHRD",
            "vp_version": "1.0",
            "vp_genes": ["BRCA1", "TP53"],
        }
    ]
    db = FakePoolDB(pool_row={"id": 1, "status": "sequencing"}, sample_rows=sample_rows)
    monkeypatch.setattr(api_pools, "remote_exec", lambda cmd: {"ok": True, "stdout": ""})
    monkeypatch.setattr(api_pools, "submit_pool_script", lambda pool_code, pipeline_type=None: {"ok": True})

    result = api_pools.update_pool_status(
        pool_code="Pool_4019",
        body=api_pools.PoolStatusUpdate(status="pipeline"),
        db=db,
        x_api_key="unit-key",
    )

    assert result["ok"] is True
    expected = tmp_path / "analysis" / "Pool_4019" / "vPanels" / "26SP152M0054-510311771-T.RMH200SolidHRD.genelist"
    assert expected.exists()
    assert expected.read_text(encoding="utf-8") == "BRCA1\nTP53\n"
    assert not (tmp_path / "analysis" / "Pool_4019" / "vPanels" / "26SP152M0054-510311771-T.RMH200SolidHRDv1.0.genelist").exists()


def test_update_pool_status_exports_lung_panel_without_trailing_version_token(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    sample_rows = [
        {
            "id": 13,
            "molecular_sample_id": "26SP161M0054-510299823-T",
            "ngs_sample_name": "NGS13",
            "vpanel_text": "Lungv3.0Extendedv1.0",
            "vp_name": "",
            "vp_version": "",
            "vp_genes": ["ALK", "EGFR"],
        }
    ]
    db = FakePoolDB(pool_row={"id": 1, "status": "sequencing"}, sample_rows=sample_rows)
    monkeypatch.setattr(api_pools, "remote_exec", lambda cmd: {"ok": True, "stdout": ""})
    monkeypatch.setattr(api_pools, "submit_pool_script", lambda pool_code, pipeline_type=None: {"ok": True})

    result = api_pools.update_pool_status(
        pool_code="Pool_4019",
        body=api_pools.PoolStatusUpdate(status="pipeline"),
        db=db,
        x_api_key="unit-key",
    )

    assert result["ok"] is True
    expected = tmp_path / "analysis" / "Pool_4019" / "vPanels" / "26SP161M0054-510299823-T.Lungv3.0Extended.genelist"
    assert expected.exists()
    assert expected.read_text(encoding="utf-8") == "ALK\nEGFR\n"
    assert not (tmp_path / "analysis" / "Pool_4019" / "vPanels" / "26SP161M0054-510299823-T.Lungv3.0Extendedv1.0.genelist").exists()
