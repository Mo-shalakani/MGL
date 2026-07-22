from __future__ import annotations

import os
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

# Keep this test unit-level and independent from optional SSH deps.
if "paramiko" not in sys.modules:
    sys.modules["paramiko"] = SimpleNamespace()

from app.routes import pages
from starlette.datastructures import URLPath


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

    def scalar(self):
        if self._row is None:
            return None
        if isinstance(self._row, dict) and "status" in self._row:
            return self._row["status"]
        return self._row

    def scalar_one(self):
        if self._row is None:
            raise AssertionError("Expected scalar value")
        if isinstance(self._row, dict) and "status" in self._row:
            return self._row["status"]
        return self._row


class _DummyResult:
    pass


class FakePagesDB:
    def __init__(
        self,
        *,
        pool_row: dict | None,
        sample_rows: list[dict] | None = None,
        rerun_row: dict | None = None,
    ):
        self.pool_row = pool_row
        self.sample_rows = sample_rows or []
        self.rerun_row = rerun_row
        self.commit_calls = 0
        self.sql_calls: list[str] = []

    def execute(self, statement, params=None):
        sql = str(statement)
        self.sql_calls.append(sql)

        if "SELECT pool_code, status::text AS status FROM mdx.pools WHERE id=:pid" in sql:
            return _MappingsResult(self.pool_row)
        if "SELECT id, pool_code, status, pipeline FROM mdx.pools WHERE id = :pid" in sql:
            return _MappingsResult(self.pool_row)
        if "FROM mdx.pools p" in sql and "JOIN mdx.samples s ON s.pool_id = p.id" in sql and "s.id = :sid" in sql:
            return _MappingsResult(self.rerun_row)
        if "SELECT id, pool_id, coverage, min_freq, min_alt, vpanel, vpanel_id, target_bed FROM mdx.samples WHERE id=:sid AND pool_id=:pid" in sql:
            return _MappingsResult({"id": 1, "pool_id": 1, "coverage": None, "min_freq": None, "min_alt": None, "vpanel": None, "vpanel_id": None, "target_bed": None})
        if "SELECT status::text FROM mdx.pools WHERE id=:pid" in sql:
            return _MappingsResult({"status": self.pool_row.get("status") if self.pool_row else None})
        if "FROM mdx.samples s" in sql and "JOIN mdx.pools p" in sql:
            return _MappingsResult(None, self.sample_rows)
        if "FROM mdx.samples s" in sql and "LEFT JOIN mdx.vpanels" in sql:
            return _MappingsResult(None, self.sample_rows)
        if "INSERT INTO mdx.audit_logs" in sql:
            return _DummyResult()
        if "UPDATE mdx.pools SET status = 'processed'::mdx.pool_status WHERE id = :pid" in sql:
            return _DummyResult()
        if "UPDATE mdx.pools SET status = :s WHERE id = :pid" in sql:
            return _DummyResult()
        if "UPDATE mdx.pools SET status = CAST(:s AS mdx.pool_status) WHERE id=:pid" in sql:
            return _DummyResult()
        if "UPDATE mdx.samples SET" in sql:
            return _DummyResult()

        raise AssertionError(f"Unexpected SQL in test double: {sql}")

    def commit(self) -> None:
        self.commit_calls += 1

    def rollback(self) -> None:
        pass


class FakeEpicSpecimenSourceDB:
    def __init__(self, mappings: dict[str, dict[str, str]]):
        self.mappings = mappings

    def execute(self, statement, params=None):
        sql = str(statement)
        if "FROM mdx.epic_specimen_source" not in sql:
            raise AssertionError(f"Unexpected SQL in test double: {sql}")
        specimen_source_id = str((params or {}).get("id") or "")
        return _MappingsResult(self.mappings.get(specimen_source_id))


class FakeBackgroundTasks:
    def __init__(self):
        self.calls: list[str] = []

    def add_task(self, func, *args, **kwargs):
        self.calls.append(getattr(func, "__name__", repr(func)))


def _make_request(*, csrf_token: str, path: str = "/unit-test", query_string: str = "", route_name: str = "unit-test") -> object:
    from starlette.requests import Request

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "path": path,
        "raw_path": path.encode("latin-1"),
        "query_string": query_string.encode("latin-1"),
        "scheme": "http",
        "server": ("testserver", 80),
        "client": ("127.0.0.1", 12345),
        "headers": [
            (b"cookie", f"{pages.CSRF_COOKIE_NAME}={csrf_token}".encode("latin-1")),
            (b"x-csrf-token", csrf_token.encode("latin-1")),
        ],
        "app": SimpleNamespace(
            url_path_for=lambda name, **params: URLPath(
                "/" if name == "home" else f"/pools/{params.get('pool_id')}"
            )
        ),
        "router": SimpleNamespace(
            url_path_for=lambda name, **params: URLPath(
                "/" if name == "home" else f"/pools/{params.get('pool_id')}"
            )
        ),
    }
    return Request(scope)


class _FakeHomeDB:
    def __init__(self, rows: list[dict], total: int):
        self.rows = rows
        self.total = total
        self.sql_calls: list[str] = []
        self.params: list[dict | None] = []

    def execute(self, statement, params=None):
        sql = str(statement)
        self.sql_calls.append(sql)
        self.params.append(params)

        if "SELECT COUNT(*) FROM mdx.pools" in sql:
            return _MappingsResult(self.total)
        if "FROM mdx.pools p" in sql and "LEFT JOIN mdx.v_pool_summary" in sql:
            limit = int((params or {}).get("limit") or 0)
            offset = int((params or {}).get("offset") or 0)
            return _MappingsResult(None, self.rows[offset : offset + limit])
        if "SELECT details FROM mdx.audit_logs" in sql:
            return _MappingsResult(None, [])
        if "SELECT name, version" in sql and "FROM mdx.vpanels" in sql:
            return _MappingsResult(None, [])
        raise AssertionError(f"Unexpected SQL in test double: {sql}")

    def commit(self) -> None:
        pass

    def rollback(self) -> None:
        pass


class _CapturedTemplateResponse:
    def __init__(self, context: dict):
        self.context = context
        self.headers: dict[str, str] = {}
        self.cookies: list[tuple] = []

    def set_cookie(self, *args, **kwargs):
        self.cookies.append((args, kwargs))


def test_home_paginates_and_sorts_by_last_run_at(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [
        {"id": 1, "pool_code": "Pool_A", "name": "Pool A", "status": "sequencing", "pipeline": None, "run_folder_id": None, "sample_count": 4, "last_run_at": None},
        {"id": 2, "pool_code": "Pool_B", "name": "Pool B", "status": "sequencing", "pipeline": None, "run_folder_id": None, "sample_count": 1, "last_run_at": None},
        {"id": 3, "pool_code": "Pool_C", "name": "Pool C", "status": "completed", "pipeline": "somatic", "run_folder_id": "RF3", "sample_count": 6, "last_run_at": None},
    ]
    db = _FakeHomeDB(rows=rows, total=3)
    request = _make_request(csrf_token="csrf-token", path="/", query_string="page=2&page_size=2&select_tab=list")

    captured: dict[str, dict] = {}

    def _fake_template_response(request, template_name, context):
        captured["template_name"] = template_name
        captured["context"] = context
        return _CapturedTemplateResponse(context)

    monkeypatch.setattr(pages.templates, "TemplateResponse", _fake_template_response)

    response = pages.home(request=request, user={"id": 1}, db=db, page=2, page_size=2)

    assert captured["template_name"] == "home.html"
    assert [row["id"] for row in captured["context"]["pools"]] == [3]
    assert captured["context"]["pagination"]["page"] == 2
    assert captured["context"]["pagination"]["total_pages"] == 2
    assert captured["context"]["pagination"]["start_item"] == 3
    assert captured["context"]["pagination"]["end_item"] == 3
    assert "ORDER BY v.last_run_at DESC NULLS LAST, p.pool_code ASC" in db.sql_calls[1]
    assert db.params[1] == {"limit": 2, "offset": 2}
    assert response.headers["Cache-Control"] == "no-store"


def test_normalize_vpanel_gene_query_enforces_and_semantics() -> None:
    genes = pages._normalize_vpanel_gene_query("brca1, tp53, BRCA1")
    assert genes == ["BRCA1", "TP53"]

    filters, params = pages._build_vpanel_gene_filters("brca1, tp53")
    assert len(filters) == 2
    assert filters[0].startswith("EXISTS (SELECT 1 FROM unnest")
    assert params == {"gene_0": "BRCA1", "gene_1": "TP53"}


def test_trenda_overall_performance_is_low_when_aligned_value_falls_outside_fixed_range() -> None:
    result = pages._calculate_trenda_overall_performance(
        {"% Aligned": 3.0},
        {"% Aligned": {"mean": 1.7, "sd": 0.5}},
    )

    assert result["label"] == "Low"
    assert result["cls"] == "lj-low"


def test_trenda_overall_performance_is_low_when_error_rate_is_above_threshold() -> None:
    result = pages._calculate_trenda_overall_performance(
        {"Error Rate": 1.2},
        {"Error Rate": {"mean": 0.6, "sd": 0.2}},
    )

    assert result["label"] == "Low"
    assert result["cls"] == "lj-low"


def test_trenda_overall_performance_ignores_non_validated_metric_outliers() -> None:
    result = pages._calculate_trenda_overall_performance(
        {"Cluster Count": 999999999},
        {"Cluster Count": {"mean": 1.0, "sd": 1.0}},
    )

    assert result["label"] == "No data"
    assert result["cls"] == "lj-nd"


def test_trenda_overall_performance_checks_read_pf_threshold() -> None:
    result = pages._calculate_trenda_overall_performance(
        {"% Read Pf": 72.0},
        {},
    )

    assert result["label"] == "Low"
    assert result["cls"] == "lj-low"


def test_trenda_overall_performance_checks_yield_g_by_reagent() -> None:
    result = pages._calculate_trenda_overall_performance(
        {"Yield G": 199.0, "reagent_kit": "SP300"},
        {},
    )

    assert result["label"] == "Low"
    assert result["cls"] == "lj-low"


def test_load_brca_gene_report_means_uses_overall_mean_cov_file_value(tmp_path: Path) -> None:
    report_path = tmp_path / "sample.gene-report.tsv"
    overall_cov_path = tmp_path / "sample.qc-coverage-region-1_overall_mean_cov.csv"
    report_path.write_text(
        "\n".join(
            [
                "Gene\tMean",
                "BRCA1\t101.25",
                "BRCA2\t202.5",
                "TP53\t303.75",
            ]
        ),
        encoding="utf-8",
    )
    overall_cov_path.write_text(
        "Average alignment coverage over /mnt/data/example.bed, 1321.55\n",
        encoding="utf-8",
    )

    result = pages._load_brca_gene_report_means(report_path, overall_mean_cov_path=overall_cov_path)
    assert result["brca1_mean"] == 101.25
    assert result["brca2_mean"] == 202.5
    assert result["brca_blend_mean_depth"] == 1321.55
    assert result["brca_blend_label"] == "GermPosCtrl"
    assert result["brca_gene_report_error"] is None


def test_load_brca_gene_report_means_preserves_germposctrl_label_when_present(tmp_path: Path) -> None:
    report_path = tmp_path / "sample.gene-report.tsv"
    overall_cov_path = tmp_path / "sample.qc-coverage-region-1_overall_mean_cov.csv"
    report_path.write_text(
        "\n".join(
            [
                "Gene\tMean",
                "BRCA1\t100",
                "BRCA2\t200",
                "GermPosCtrl\t300",
            ]
        ),
        encoding="utf-8",
    )
    overall_cov_path.write_text(
        "Average alignment coverage over /mnt/data/example.bed, 999.0\n",
        encoding="utf-8",
    )

    result = pages._load_brca_gene_report_means(report_path, overall_mean_cov_path=overall_cov_path)
    assert result["brca_blend_mean_depth"] == 999.0
    assert result["brca_blend_label"] == "GermPosCtrl"


def test_load_brca_gene_report_means_uses_preferred_control_label_when_row_absent(tmp_path: Path) -> None:
    report_path = tmp_path / "sample.gene-report.tsv"
    report_path.write_text(
        "\n".join(
            [
                "Gene\tMean",
                "BRCA1\t100",
                "BRCA2\t200",
                "TP53\t300",
            ]
        ),
        encoding="utf-8",
    )

    result = pages._load_brca_gene_report_means(
        report_path,
        preferred_control_label="BRCA_Blend",
    )
    assert result["brca_blend_mean_depth"] is None
    assert result["brca_blend_label"] == "BRCA_Blend"


def test_find_brca_overall_mean_cov_file_matches_brca_blend_to_germposctrl_alias(tmp_path: Path) -> None:
    stats_root = tmp_path
    cov_file = stats_root / "RMH200Solidv3BRCA_Blend-T.qc-coverage-region-1_overall_mean_cov.csv"
    cov_file.write_text("Average alignment coverage over /mnt/data/example.bed, 1234.5\n", encoding="utf-8")

    found = pages._find_brca_overall_mean_cov_file(
        stats_root,
        "RMH200Solidv3GermPosCtrl-T",
    )
    assert found == cov_file


def test_apply_epic_specimen_source_mapping_promotes_pcgrcode_for_sql_and_hpc() -> None:
    rows = [
        {"tumour_type": "84"},
        {"tumour_type": ""},
        {"tumour_type": "999", "specimensourcedescription": "Original desc"},
    ]
    db = FakeEpicSpecimenSourceDB(
        {
            "84": {
                "pcgrcode": "0|Any",
                "specimen_source_description": "Any tumour type",
            }
        }
    )

    pages._apply_epic_specimen_source_mapping(rows, db)

    assert rows[0]["tumour_type"] == "0|Any"
    assert rows[0]["specimensourcedescription"] == "Any tumour type"
    assert rows[1]["tumour_type"] == "0|Any"
    assert rows[1]["specimensourcedescription"] == ""
    assert rows[2]["tumour_type"] == "999"
    assert rows[2]["specimensourcedescription"] == "Original desc"


def test_download_pool_tracker_xlsx_generates_missing_file_on_demand(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        pages,
        "get_settings",
        lambda: SimpleNamespace(
            report_formatter_root=str(tmp_path / "reports"),
            resources_root=str(Path(__file__).resolve().parents[1] / "7.resources"),
        ),
    )
    db = FakePagesDB(
        pool_row={"pool_code": "Pool_42", "status": "completed"},
        sample_rows=[
            {
                "id": 1,
                "molecular_sample_id": "MS1",
                "ngs_sample_name": "NGS1",
                "vpanel_text": "Legacy Panel",
                "vp_name": "Legacy Panel",
                "vp_version": "1.0",
                "vp_genes": ["BRCA1", "TP53"],
            }
        ],
    )

    response = pages.download_pool_tracker_xlsx(pool_id=1, user={"id": 7}, db=db)

    tracker_path = tmp_path / "reports" / "001.reports" / "Pool_42" / "Pool_42.tracker.xlsx"
    assert tracker_path.exists()
    assert response.path == str(tracker_path)
    assert db.commit_calls == 0


def test_process_pool_exports_genelist_before_background_reports(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        pages,
        "get_settings",
        lambda: SimpleNamespace(
            report_formatter_root=str(tmp_path / "reports"),
            analysis_root=str(tmp_path / "analysis"),
            somatic_import_enabled=False,
            germline_import_enabled=False,
            cfdna_import_enabled=False,
            mixed_import_enabled=False,
            remote_webserver_host="",
            remote_host="",
            remote_webserver_port=22,
            remote_port=22,
            remote_webserver_user="",
            remote_user="",
            remote_webserver_password="",
            remote_password="",
            remote_webserver_python_cmd="python3",
            remote_python_cmd="python3",
            remote_webserver_tech_reports_script="/tmp/tech.py",
            remote_tech_reports_script="/tmp/tech.py",
            database_url="postgresql://example",
            tech_transfer_enabled=True,
            tech_transfer_host="alma.icr.ac.uk",
        ),
    )

    call_log: list[str] = []

    def _fake_export(db, pool_id, pool_code):
        call_log.append("genelist_export")
        return SimpleNamespace(
            analysis_output_dir=tmp_path / "analysis" / pool_code / "vPanels",
            report_output_dir=tmp_path / "reports" / "001.reports" / pool_code / "vPanels",
            count=1,
            files_written=1,
            failed_count=0,
            failures=[],
        )

    def _fake_tracker_export(db, pool_id, pool_code):
        call_log.append("tracker_export")
        return tmp_path / "reports" / "001.reports" / pool_code / f"{pool_code}.tracker.xlsx"

    monkeypatch.setattr(pages, "export_pool_vpanel_genelists", _fake_export)
    monkeypatch.setattr(pages, "_generate_pool_tracker_xlsx", _fake_tracker_export)

    db = FakePagesDB(pool_row={"id": 1, "pool_code": "Pool_1", "status": "completed", "pipeline": "somatic"})
    bg = FakeBackgroundTasks()
    request = _make_request(csrf_token="csrf-token")

    response = pages.process_pool(
        pool_id=1,
        request=request,
        confirm_text="Confirm",
        csrf_token="csrf-token",
        db=db,
        user={"id": 99, "email": "unit@example.com"},
        background_tasks=bg,
    )

    assert response.status_code == 303
    assert call_log[:2] == ["genelist_export", "tracker_export"]
    assert bg.calls[:2] == ["_run_pool_technical_transfer", "_run_generate_tech_reports"]
    assert db.commit_calls == 2


def test_run_pool_technical_transfer_task_uses_pool_specific_workdirs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = SimpleNamespace(
        tech_transfer_enabled=True,
        tech_transfer_host="alma.icr.ac.uk",
        tech_transfer_port=22,
        tech_transfer_user="transgen-mdx",
        tech_transfer_password="secret",
        tech_transfer_python_cmd="python3",
        tech_transfer_script_path="/remote/transfer_run.py",
        tech_transfer_gosh_remote_dir="/remote/gosh/MGL_transfer",
        tech_transfer_barts_remote_dir="/remote/barts/MGL_transfer",
        tech_transfer_gosh_command="/remote/gosh/transfer_DNA.py",
        tech_transfer_barts_command="/remote/barts/transfer_DNA.py",
    )
    monkeypatch.setattr(pages, "get_settings", lambda: settings)

    calls: list[dict] = []

    def _fake_submit_pool_transfers(db, *, pool_id, pool_code, dry_run=False):
        calls.append({"pool_id": pool_id, "pool_code": pool_code, "dry_run": dry_run})
        return [
            SimpleNamespace(
                origin="GOSH",
                sample_ids=["G1"],
                work_dir="/remote/gosh/MGL_transfer/Pool_20260010",
                downstream_command="/remote/gosh/transfer_DNA.py",
                command="python3 /remote/transfer_run.py --pool Pool_20260010 --origin GOSH --work-dir /remote/gosh/MGL_transfer/Pool_20260010 --command /remote/gosh/transfer_DNA.py",
                remote_result={"ok": True, "stdout": "Submitted batch job 123"},
            ),
            SimpleNamespace(
                origin="BARTS",
                sample_ids=["B1"],
                work_dir="/remote/barts/MGL_transfer/Pool_20260010",
                downstream_command="/remote/barts/transfer_DNA.py",
                command="python3 /remote/transfer_run.py --pool Pool_20260010 --origin BARTS --work-dir /remote/barts/MGL_transfer/Pool_20260010 --command /remote/barts/transfer_DNA.py",
                remote_result={"ok": True, "stdout": "Submitted batch job 124"},
            ),
        ]

    monkeypatch.setattr(pages, "submit_pool_transfers", _fake_submit_pool_transfers)

    class _SessionDB:
        def __init__(self):
            self.actions: list[str] = []
            self.commit_calls = 0

        def execute(self, statement, params=None):
            self.actions.append((params or {}).get("action") or "tech_transfer_start")
            return _DummyResult()

        def commit(self):
            self.commit_calls += 1

        def close(self):
            pass

    fake_session = _SessionDB()
    monkeypatch.setattr(pages, "SessionLocal", lambda: fake_session, raising=False)

    # SessionLocal is imported inside the task from app.db, so patch there too.
    import app.db as app_db
    monkeypatch.setattr(app_db, "SessionLocal", lambda: fake_session)

    pages._run_pool_technical_transfer_task(
        pool_id=119,
        pool_code="Pool_20260010",
        user_id=7,
    )

    assert calls == [{"pool_id": 119, "pool_code": "Pool_20260010", "dry_run": False}]
    assert fake_session.commit_calls == 2
    assert fake_session.actions == ["tech_transfer_start", "tech_transfer_result"]


def test_pick_sample_display_id_prefers_molecular_then_ngs_then_db_id() -> None:
    assert pages._pick_sample_display_id({"molecular_sample_id": "MS11", "ngs_sample_name": "NGS11", "sample_id": 5}) == "MS11"
    assert pages._pick_sample_display_id({"molecular_sample_id": "", "ngs_sample_name": "NGS11", "sample_id": 5}) == "NGS11"
    assert pages._pick_sample_display_id({"molecular_sample_id": "", "ngs_sample_name": "", "sample_id": 5}) == "5"


def test_find_latest_sample_report_file_uses_strict_reports_pdf_glob(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "reports" / "001.reports" / "Pool_20260001" / "Reports" / "MS11"
    root.mkdir(parents=True, exist_ok=True)
    older = root / "MS11.pdf"
    newer = root / "MS11.extra.pdf"
    older.write_text("pdf", encoding="utf-8")
    newer.write_text("pdf", encoding="utf-8")
    os.utime(older, (1000, 1000))
    os.utime(newer, (2000, 2000))

    monkeypatch.setattr(
        pages,
        "get_settings",
        lambda: SimpleNamespace(report_formatter_root=str(tmp_path / "reports")),
    )
    chosen = pages._find_latest_sample_report_file("Pool_20260001", "MS11")
    assert chosen is not None
    assert chosen.name == "MS11.extra.pdf"


def test_rerun_sample_report_queues_background_task(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        pages,
        "get_settings",
        lambda: SimpleNamespace(
            remote_webserver_host="",
            remote_host="",
            remote_webserver_port=22,
            remote_port=22,
            remote_webserver_user="",
            remote_user="",
            remote_webserver_password="",
            remote_password="",
            remote_webserver_python_cmd="python3",
            remote_python_cmd="python3",
            remote_webserver_tech_reports_script="/tmp/tech.py",
            remote_tech_reports_script="/tmp/tech.py",
            database_url="postgresql://example",
        ),
    )
    db = FakePagesDB(
        pool_row={"id": 1, "pool_code": "Pool_20260001", "status": "processed", "pipeline": "somatic"},
        rerun_row={
            "pool_id": 1,
            "pool_code": "Pool_20260001",
            "pool_status": "processed",
            "sample_pk": 10,
            "sample_id": 10,
            "molecular_sample_id": "MS11",
            "ngs_sample_name": "NGS11",
            "external": True,
        },
    )
    bg = FakeBackgroundTasks()
    request = _make_request(csrf_token="csrf-token")

    resp = pages.rerun_sample_report(
        pool_id=1,
        sample_id=10,
        request=request,
        csrf_token="csrf-token",
        db=db,
        user={"id": 7, "email": "unit@example.com"},
        background_tasks=bg,
    )

    assert resp.status_code == 303
    assert "msg=report_rerun_submitted" in str(resp.headers.get("location"))
    assert bg.calls and bg.calls[0] == "_run_generate_tech_reports_task"
    assert db.commit_calls == 1


def test_remote_exec_on_wraps_message_less_execution_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services import remote_runner

    class _FakeSSHClient:
        def set_missing_host_key_policy(self, policy) -> None:
            pass

        def connect(self, **kwargs) -> None:
            return None

        def exec_command(self, cmd, timeout=None):
            raise RuntimeError()

        def close(self) -> None:
            pass

    monkeypatch.setattr(remote_runner, "get_settings", lambda: SimpleNamespace(remote_connect_timeout_seconds=1, remote_command_timeout_seconds=1))
    monkeypatch.setattr(remote_runner.paramiko, "SSHClient", _FakeSSHClient, raising=False)
    monkeypatch.setattr(remote_runner.paramiko, "AutoAddPolicy", lambda: object(), raising=False)

    with pytest.raises(remote_runner.RemoteSubmitError) as excinfo:
        remote_runner.remote_exec_on("example.org", 22, "user", "pw", "echo hi")

    assert "SSH execution failed: RuntimeError" in str(excinfo.value)


def test_build_proc_status_from_audits_keeps_latest_per_sample() -> None:
    audits = [
        {
            "results": [
                {"sample": "MS_A", "genelist_ok": True, "returncode": 0},
                {"sample": "MS_B", "genelist_ok": True, "returncode": 0},
            ]
        },
        {
            "results": [
                {"sample": "MS_A", "genelist_ok": True, "returncode": 1},
            ]
        },
    ]
    out = pages._build_proc_status_from_audits(audits)
    assert out["MS_A"]["report_ok"] is True
    assert out["MS_B"]["report_ok"] is True


def test_load_proc_status_for_pool_merges_multiple_audits() -> None:
    class _DB:
        def execute(self, statement, params=None):
            sql = str(statement)
            if "FROM mdx.audit_logs" in sql and "action='format_reports'" in sql:
                class _Res:
                    def scalars(self):
                        class _Scalars:
                            def all(self):
                                return [
                                    {"results": [{"sample": "MS11", "genelist_ok": True, "returncode": 0}]},
                                    {"results": [{"sample": "MS22", "genelist_ok": True, "returncode": 1}]},
                                ]
                        return _Scalars()
                return _Res()
            raise AssertionError(f"Unexpected SQL: {sql}")

    out = pages._load_proc_status_for_pool(_DB(), 1)
    assert out["MS11"]["report_ok"] is True
    assert out["MS22"]["report_ok"] is False
