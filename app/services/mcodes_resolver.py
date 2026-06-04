from __future__ import annotations

"""Resolve sample tumour_type values using MarsGenReporter sample-mcodes API.

Teaching note:
- This service is intentionally isolated from route handlers so we can unit-test
  API parsing, normalization, and DB mapping logic in one place.
- The lookup key is the API response field `tumourtype`, normalized by replacing
  spaces with `-` (e.g., "Bone Marrow" -> "Bone-Marrow") before matching
  against mdx.epic_specimen_source.specimen_source_description.
"""

from dataclasses import dataclass
import re
from typing import Any, Dict, Optional

import requests
from sqlalchemy import text
from sqlalchemy.orm import Session

from ..config import get_settings


_SKIP_SAMPLE_KEYWORDS = ("RMH200", "HAEMONC", "CONTROL", "CTRL")


@dataclass
class McodesLookupError:
    line: int
    sample_id: str
    reason: str


@dataclass
class McodesLookupSummary:
    checked: int = 0
    skipped: int = 0
    mapped: int = 0
    failed: int = 0
    errors: list[McodesLookupError] | None = None


def should_skip_mcodes_lookup(sample_id: str) -> bool:
    sid = (sample_id or "").upper()
    if not sid:
        return False
    return any(tok in sid for tok in _SKIP_SAMPLE_KEYWORDS)


def format_mcodes_lookup_sample_id(sample_id: str) -> str:
    """Normalize local sample IDs into Reporter sample-mcodes lookup IDs.

    Rules:
    - If first token is a compact ID (e.g. 25SP070M0180), insert '-' after first 4 chars:
      25SP070M0180 -> 25SP-070M0180
    - If already split as 2 tokens before optional suffixes (e.g. 26SP-013M0005-T),
      keep first two tokens: 26SP-013M0005
    - Otherwise, return best-effort original tokenized form.
    """
    raw = (sample_id or "").strip()
    if not raw:
        return ""
    parts = [p for p in raw.split("-") if p != ""]
    if not parts:
        return raw

    first = parts[0].strip()
    if len(first) > 4:
        return f"{first[:4]}-{first[4:]}"

    if len(first) == 4 and len(parts) >= 2:
        second = parts[1].strip()
        if second:
            return f"{first}-{second}"

    return first


def normalize_mcodes_tumourtype(value: str) -> str:
    """Normalize API tumourtype to match local specimen source style.

    Rule agreed with operations:
    - collapse repeated spaces
    - replace spaces with '-' for lookup
    """
    txt = (value or "").strip()
    # Treat commas and whitespace as separators and normalize to hyphen-delimited token form.
    txt = re.sub(r"[\s,]+", "-", txt)
    txt = re.sub(r"-+", "-", txt).strip("-")
    return txt


def normalize_uploaded_any_tumour_type(value: str) -> str:
    """Canonicalize uploaded 'any tumour type' variants to 0|Any."""
    txt = (value or "").strip()
    if not txt:
        return txt
    norm = re.sub(r"[\s,_-]+", "", txt).lower()
    # Accept common sheet variants like:
    # - 0| any tumour type
    # - 0|any tumour type
    # - 0|anytumourtype
    if norm in {"0|anytumourtype", "0|anytumortype"}:
        return "0|Any"
    return txt


def _login(base: str, username: str, password: str, timeout: int) -> str:
    url = base.rstrip("/") + "/login"
    resp = requests.post(url, json={"username": username, "password": password}, timeout=timeout)
    resp.raise_for_status()
    data = resp.json()
    if isinstance(data, dict):
        for k in ("token", "access_token", "accessToken", "jwt", "id_token"):
            v = data.get(k)
            if isinstance(v, str) and v:
                return v
    if isinstance(data, str) and data:
        return data
    raise RuntimeError("Reporter login succeeded but token was not present")


def _build_specimen_source_map(db: Session) -> dict[str, tuple[str, str]]:
    rows = db.execute(
        text(
            """
            SELECT specimen_source_description, pcgrcode
            FROM mdx.epic_specimen_source
            WHERE specimen_source_description IS NOT NULL
              AND pcgrcode IS NOT NULL
            """
        )
    ).mappings().all()
    out: dict[str, tuple[str, str]] = {}
    for row in rows:
        desc = (row.get("specimen_source_description") or "").strip()
        pcgr = (row.get("pcgrcode") or "").strip()
        if not desc or not pcgr:
            continue
        key = normalize_mcodes_tumourtype(desc).lower()
        out[key] = (pcgr, desc)
    return out


def _normalize_mcodes_payload(payload: Any) -> list[dict[str, Any]]:
    """Return a uniform list view over Reporter mcodes responses.

    Teaching note:
    - Some deployments return a single object for one match.
    - Others return a JSON array of objects.
    - Normalizing here keeps the rest of the resolver simple and testable.
    """
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, dict):
        return [payload]
    return []


def apply_mcodes_tumourtype_overrides(
    rows: list[dict[str, Any]],
    db: Session,
    pipeline_type: str,
    *,
    settings: Optional[Any] = None,
) -> McodesLookupSummary:
    """Override row tumour_type using Reporter sample-mcodes lookup.

    Only active for somatic/germline uploads.
    """
    p = (pipeline_type or "").strip().lower()
    summary = McodesLookupSummary(errors=[])
    if p not in {"somatic", "germline"}:
        return summary

    cfg = settings or get_settings()
    if not bool(getattr(cfg, "mcodes_lookup_enabled", True)):
        return summary

    specimen_source_map = _build_specimen_source_map(db)
    if not specimen_source_map:
        summary.failed = len(rows)
        summary.errors.append(
            McodesLookupError(
                line=0,
                sample_id="*",
                reason="Local EpicSpecimenSource mapping table is empty; cannot resolve tumour types",
            )
        )
        return summary

    try:
        token = _login(
            getattr(cfg, "external_api_base_url"),
            getattr(cfg, "external_api_username"),
            getattr(cfg, "external_api_password"),
            int(getattr(cfg, "external_api_timeout_seconds", 20)),
        )
    except Exception as exc:
        summary.failed = len(rows)
        summary.errors.append(McodesLookupError(line=0, sample_id="*", reason=f"Reporter login failed: {exc}"))
        return summary

    endpoint_path = str(getattr(cfg, "mcodes_endpoint_path", "/sample-mcodes") or "/sample-mcodes")
    endpoint = getattr(cfg, "external_api_base_url").rstrip("/") + "/" + endpoint_path.lstrip("/")
    timeout_s = int(getattr(cfg, "mcodes_timeout_seconds", 10))
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}

    cache: Dict[str, tuple[bool, str]] = {}

    for idx, row in enumerate(rows, start=2):
        sample_id = str(row.get("samp_id") or row.get("molecular_sample_id") or row.get("samp_name") or "").strip()
        line_no = int(row.get("__line_number") or idx)
        if not sample_id:
            summary.checked += 1
            summary.failed += 1
            summary.errors.append(McodesLookupError(line=line_no, sample_id="", reason="Missing sample id for mcodes lookup"))
            continue
        if should_skip_mcodes_lookup(sample_id):
            row["tumour_type"] = normalize_uploaded_any_tumour_type(str(row.get("tumour_type") or ""))
            summary.skipped += 1
            continue

        lookup_sample_id = format_mcodes_lookup_sample_id(sample_id)
        summary.checked += 1
        cached = cache.get(lookup_sample_id)
        if cached is not None:
            ok_cached, val_cached = cached
            if ok_cached:
                row["tumour_type"] = val_cached
                summary.mapped += 1
            else:
                summary.failed += 1
                summary.errors.append(McodesLookupError(line=line_no, sample_id=sample_id, reason=val_cached))
            continue

        try:
            resp = requests.get(
                endpoint,
                headers=headers,
                params={"molecular_sample_id": lookup_sample_id},
                timeout=timeout_s,
            )
        except Exception as exc:
            msg = f"sample-mcodes API request failed: {exc}"
            cache[lookup_sample_id] = (False, msg)
            summary.failed += 1
            summary.errors.append(McodesLookupError(line=line_no, sample_id=sample_id, reason=msg))
            continue

        if resp.status_code != 200:
            msg = f"sample-mcodes API returned HTTP {resp.status_code}"
            cache[lookup_sample_id] = (False, msg)
            summary.failed += 1
            summary.errors.append(McodesLookupError(line=line_no, sample_id=sample_id, reason=msg))
            continue

        try:
            payload = resp.json()
        except Exception:
            msg = "sample-mcodes API returned non-JSON payload"
            cache[lookup_sample_id] = (False, msg)
            summary.failed += 1
            summary.errors.append(McodesLookupError(line=line_no, sample_id=sample_id, reason=msg))
            continue

        records = _normalize_mcodes_payload(payload)
        if not records:
            msg = "Sample not present in mcodes"
            cache[lookup_sample_id] = (False, msg)
            summary.failed += 1
            summary.errors.append(McodesLookupError(line=line_no, sample_id=sample_id, reason=msg))
            continue

        first = records[0]
        raw_tumourtype = str(first.get("tumourtype") or "").strip()
        if not raw_tumourtype:
            msg = "sample-mcodes response missing tumourtype"
            cache[lookup_sample_id] = (False, msg)
            summary.failed += 1
            summary.errors.append(McodesLookupError(line=line_no, sample_id=sample_id, reason=msg))
            continue

        lookup_key = normalize_mcodes_tumourtype(raw_tumourtype).lower()
        mapped = specimen_source_map.get(lookup_key)
        if not mapped:
            msg = f"No EpicSpecimenSource mapping for tumourtype '{normalize_mcodes_tumourtype(raw_tumourtype)}'"
            cache[lookup_sample_id] = (False, msg)
            summary.failed += 1
            summary.errors.append(McodesLookupError(line=line_no, sample_id=sample_id, reason=msg))
            continue

        pcgrcode, specimen_desc = mapped
        row["tumour_type"] = pcgrcode
        row["specimensourcedescription"] = specimen_desc
        cache[lookup_sample_id] = (True, pcgrcode)
        summary.mapped += 1

    return summary
