from __future__ import annotations

from types import SimpleNamespace

from app.services import mcodes_resolver


class _FakeMappings:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows


class _FakeExecuteResult:
    def __init__(self, rows):
        self._rows = rows

    def mappings(self):
        return _FakeMappings(self._rows)


class _FakeDB:
    def __init__(self, rows):
        self._rows = rows

    def execute(self, *_args, **_kwargs):
        return _FakeExecuteResult(self._rows)


class _Resp:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload if payload is not None else {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


def _settings() -> SimpleNamespace:
    return SimpleNamespace(
        mcodes_lookup_enabled=True,
        mcodes_endpoint_path="/sample-mcodes",
        mcodes_timeout_seconds=10,
        external_api_base_url="https://marsgenreporter-test.icr.ac.uk",
        external_api_username="user@example.com",
        external_api_password="secret",
        external_api_timeout_seconds=20,
    )


def test_normalize_mcodes_tumourtype_replaces_spaces_with_hyphen() -> None:
    assert mcodes_resolver.normalize_mcodes_tumourtype("Bone Marrow") == "Bone-Marrow"
    assert mcodes_resolver.normalize_mcodes_tumourtype(" Bone   Marrow ") == "Bone-Marrow"
    assert mcodes_resolver.normalize_mcodes_tumourtype("Prostate, left lobe") == "Prostate-left-lobe"


def test_should_skip_lookup_for_control_and_panel_tokens() -> None:
    assert mcodes_resolver.should_skip_mcodes_lookup("RMH200Solid-Control-1") is True
    assert mcodes_resolver.should_skip_mcodes_lookup("Any-Haemonc-X") is True
    assert mcodes_resolver.should_skip_mcodes_lookup("26SP-013M0005") is False


def test_format_mcodes_lookup_sample_id_handles_compact_and_suffixed_ids() -> None:
    assert mcodes_resolver.format_mcodes_lookup_sample_id("25SP070M0180-510212755-T") == "25SP-070M0180"
    assert mcodes_resolver.format_mcodes_lookup_sample_id("26SP-013M0005-T") == "26SP-013M0005"
    assert mcodes_resolver.format_mcodes_lookup_sample_id("26SP-013M0005") == "26SP-013M0005"


def test_skip_control_sample_canonicalizes_uploaded_any_tumour_type(monkeypatch) -> None:
    rows = [{"samp_id": "Control-ABC-1", "tumour_type": "0| any tumour type"}]
    db = _FakeDB([
        {"specimen_source_description": "Bone-Marrow", "pcgrcode": "0|bm"},
    ])

    def _fake_post(*_args, **_kwargs):
        return _Resp(payload={"token": "abc"})

    monkeypatch.setattr(mcodes_resolver.requests, "post", _fake_post)

    summary = mcodes_resolver.apply_mcodes_tumourtype_overrides(rows, db, "Somatic", settings=_settings())
    assert summary.skipped == 1
    assert rows[0]["tumour_type"] == "0|Any"


def test_apply_mcodes_overrides_tumour_type_from_pcgrcode(monkeypatch) -> None:
    rows = [{"samp_id": "25SP070M0180-510212755-T", "tumour_type": "from-sheet", "__line_number": 2}]
    db = _FakeDB([
        {"specimen_source_description": "Bone-Marrow", "pcgrcode": "0|bm"},
    ])

    def _fake_post(*_args, **_kwargs):
        return _Resp(payload={"token": "abc"})

    seen_params = {}

    def _fake_get(*_args, **_kwargs):
        seen_params.update(_kwargs.get("params") or {})
        return _Resp(payload=[{"tumourtype": "Bone Marrow"}])

    monkeypatch.setattr(mcodes_resolver.requests, "post", _fake_post)
    monkeypatch.setattr(mcodes_resolver.requests, "get", _fake_get)

    summary = mcodes_resolver.apply_mcodes_tumourtype_overrides(rows, db, "Somatic", settings=_settings())

    assert summary.failed == 0
    assert summary.mapped == 1
    assert rows[0]["tumour_type"] == "0|bm"
    assert seen_params.get("molecular_sample_id") == "25SP-070M0180"


def test_apply_mcodes_accepts_single_json_object_payload(monkeypatch) -> None:
    rows = [{"samp_id": "26SP-142M0114", "tumour_type": "from-sheet", "__line_number": 7}]
    db = _FakeDB([
        {"specimen_source_description": "Endometrium", "pcgrcode": "29|Uterus"},
    ])

    def _fake_post(*_args, **_kwargs):
        return _Resp(payload={"token": "abc"})

    seen_params = {}

    def _fake_get(*_args, **_kwargs):
        seen_params.update(_kwargs.get("params") or {})
        return _Resp(payload={"tumourtype": "Endometrium", "molecular_sample_id": "26SP-142M0114"})

    monkeypatch.setattr(mcodes_resolver.requests, "post", _fake_post)
    monkeypatch.setattr(mcodes_resolver.requests, "get", _fake_get)

    summary = mcodes_resolver.apply_mcodes_tumourtype_overrides(rows, db, "Germline", settings=_settings())

    assert summary.failed == 0
    assert summary.mapped == 1
    assert rows[0]["tumour_type"] == "29|Uterus"
    assert rows[0]["specimensourcedescription"] == "Endometrium"
    assert seen_params.get("molecular_sample_id") == "26SP-142M0114"


def test_apply_mcodes_fails_when_sample_missing(monkeypatch) -> None:
    rows = [{"samp_id": "26SP-013M0005", "__line_number": 12}]
    db = _FakeDB([
        {"specimen_source_description": "Bone-Marrow", "pcgrcode": "0|bm"},
    ])

    def _fake_post(*_args, **_kwargs):
        return _Resp(payload={"token": "abc"})

    def _fake_get(*_args, **_kwargs):
        return _Resp(payload=[])

    monkeypatch.setattr(mcodes_resolver.requests, "post", _fake_post)
    monkeypatch.setattr(mcodes_resolver.requests, "get", _fake_get)

    summary = mcodes_resolver.apply_mcodes_tumourtype_overrides(rows, db, "Germline", settings=_settings())

    assert summary.failed == 1
    assert summary.errors is not None
    assert summary.errors[0].line == 12
    assert "not present in mcodes" in summary.errors[0].reason.lower()


def test_apply_mcodes_skips_non_target_pipelines(monkeypatch) -> None:
    rows = [{"samp_id": "26SP-013M0005", "tumour_type": "from-sheet"}]
    db = _FakeDB([
        {"specimen_source_description": "Bone-Marrow", "pcgrcode": "0|bm"},
    ])

    called = {"post": 0, "get": 0}

    def _fake_post(*_args, **_kwargs):
        called["post"] += 1
        return _Resp(payload={"token": "abc"})

    def _fake_get(*_args, **_kwargs):
        called["get"] += 1
        return _Resp(payload=[{"tumourtype": "Bone Marrow"}])

    monkeypatch.setattr(mcodes_resolver.requests, "post", _fake_post)
    monkeypatch.setattr(mcodes_resolver.requests, "get", _fake_get)

    summary = mcodes_resolver.apply_mcodes_tumourtype_overrides(rows, db, "cfDNA", settings=_settings())

    assert summary.failed == 0
    assert summary.checked == 0
    assert called == {"post": 0, "get": 0}
    assert rows[0]["tumour_type"] == "from-sheet"
