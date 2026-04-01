from __future__ import annotations

"""Reusable helpers for classifying samples as technical or clinical.

Teaching note:
- Keep the matching rules in one place so import code, report generation, and
  future API endpoints can share the same definition of "technical".
- We intentionally keep a legacy fallback for older 25S/25LM-style data while
  switching the newer 26-series lookup to the 26LETTER token requested by ops.
"""

from collections.abc import Iterable
import re


_TECHNICAL_SAMPLE_PREFIXES = ("25LM", "26LM", "26LETTER")
_SECONDARY_TECHNICAL_PREFIXES = ("25S",)
_LEGACY_TECHNICAL_MARKERS = ("-25LM-", "-26LM-", "-26LETTER-")
_SECONDARY_LEGACY_TECHNICAL_MARKERS = ("-25S",)
_TECHNICAL_VPANEL_MARKERS = ("GOSH", "BARTS")
_TECHNICAL_26_LITERAL_RE = re.compile(r"^26[A-Z](?:$|[0-9])")


def _normalize_text(value: str | None) -> str:
    return (value or "").strip().upper()


def sample_id_looks_technical(
    sample_id: str | None,
    *,
    allow_secondary_id_rules: bool = True,
) -> bool:
    """Return True when a sample identifier matches a technical-report pattern.

    Teaching note:
    - "25S/26S-like" heuristics belong to secondary identifiers (NGS/display id).
    - Primary molecular ids should only use explicit technical markers unless a
      caller opts into secondary-id rules.
    """
    raw = _normalize_text(sample_id)
    if not raw:
        return False

    # Legacy exports occasionally embed the technical token in the middle of the
    # identifier, so we keep the substring fallback for backwards compatibility.
    if any(marker in raw for marker in _LEGACY_TECHNICAL_MARKERS):
        return True
    if allow_secondary_id_rules and any(marker in raw for marker in _SECONDARY_LEGACY_TECHNICAL_MARKERS):
        return True

    parts = [part.strip().upper() for part in raw.split("-") if part.strip()]
    # Newer exports can place the marker in the first chunk, while older ones
    # keep it in a later chunk. We support:
    # - Legacy explicit prefixes (25LM/26LM/26LETTER)
    # - Secondary-id only prefixes (25S)
    # - Secondary-id only 26 + literal letter tokens (e.g. 26E00004281, 26S)
    if any(
        part.startswith(_TECHNICAL_SAMPLE_PREFIXES)
        for part in parts
    ):
        return True
    if allow_secondary_id_rules and any(part.startswith(_SECONDARY_TECHNICAL_PREFIXES) for part in parts):
        return True
    if allow_secondary_id_rules and any(_TECHNICAL_26_LITERAL_RE.match(part) for part in parts):
        return True

    return False


def vpanel_looks_technical(vpanel: str | None) -> bool:
    """Return True when the vpanel text indicates a technical sample cohort."""
    raw = _normalize_text(vpanel)
    if not raw:
        return False
    return any(marker in raw for marker in _TECHNICAL_VPANEL_MARKERS)


def is_technical_sample(
    sample_ids: Iterable[str | None] | str | None = None,
    *,
    primary_sample_id: str | None = None,
    secondary_sample_id: str | None = None,
    vpanel: str | None = None,
) -> bool:
    """Classify a sample as technical if either the sample id or vpanel matches.

    The API import path passes both the molecular sample id and the display name,
    because historical data may place the technical token in either field.
    """
    if vpanel_looks_technical(vpanel):
        return True

    # Preferred explicit mode for import flows:
    # - primary_sample_id: molecular sample id
    # - secondary_sample_id: display/NGS id
    # 25S/26S rules are evaluated only on the secondary id.
    if primary_sample_id is not None or secondary_sample_id is not None:
        return (
            sample_id_looks_technical(primary_sample_id, allow_secondary_id_rules=False)
            or sample_id_looks_technical(secondary_sample_id, allow_secondary_id_rules=True)
        )

    if sample_ids is None:
        return False

    if isinstance(sample_ids, str):
        candidates: Iterable[str | None] = (sample_ids,)
    else:
        candidates = sample_ids

    return any(sample_id_looks_technical(sample_id) for sample_id in candidates)
