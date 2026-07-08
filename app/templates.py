"""
Jinja2 templates environment.

Teaching note:
- Keep template setup in one place for reuse across routers.
"""
from __future__ import annotations

from fastapi.templating import Jinja2Templates
from datetime import date, datetime


def _fmt_dt(value):
    """
    Jinja filter: format datetimes to 'DD-MM-YYYY HH:MM'.

    Accepts datetime objects or ISO-8601 strings. Returns '-' for falsy values.
    """
    if not value:
        return "-"
    dt: datetime | None = None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except Exception:
            return value
    else:
        return str(value)
    try:
        return dt.strftime("%d-%m-%Y %H:%M")
    except Exception:
        return str(value)

templates = Jinja2Templates(directory="templates")
templates.env.filters["fmt_dt"] = _fmt_dt


def _fmt_num(value, max_decimals: int = 4) -> str:
    """Format numbers compactly by trimming trailing zeros.

    Examples:
    - 0.0500 -> "0.05"
    - 0.0505 -> "0.0505"
    - None   -> ""

    Teaching note:
    - Keep display concise while preserving precision when present.
    - Use max_decimals to cap precision without showing long floats.
    """
    if value is None:
        return ""
    try:
        f = float(value)
    except Exception:
        # Fallback to string if not numeric
        return str(value)
    try:
        s = f"{f:.{max_decimals}f}"
        s = s.rstrip("0").rstrip(".")
        # Ensure "0" stays "0" and not empty
        return s if s != "" else "0"
    except Exception:
        return str(value)

templates.env.filters["fmt_num"] = _fmt_num


def _get_mapping_value(value, key: str):
    """Read a field from a dict-like row or a lightweight object."""
    if isinstance(value, dict):
        return value.get(key)
    return getattr(value, key, None)


def _last_run_search_terms(value) -> str:
    """Build date strings accepted by the client-side pool table search.

    Teaching note:
    - The home table filter is intentionally simple JavaScript substring
      matching, so we pre-render the date in the formats users naturally type.
    - Keep this aligned with the visible "Last Run" format in home.html.
    """
    if not value:
        return ""

    terms: list[str] = []
    dt: datetime | date | None = None

    if isinstance(value, (datetime, date)):
        dt = value
    elif isinstance(value, str):
        raw = value.strip()
        if raw:
            terms.append(raw)
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except Exception:
            dt = None
    else:
        terms.append(str(value))

    if dt is not None:
        short_year = str(dt.year)[-2:]
        terms.extend(
            [
                dt.isoformat(),
                dt.strftime("%Y-%m-%d %H:%M"),
                dt.strftime("%Y-%m-%d"),
                dt.strftime("%d/%m/%Y %H:%M"),
                dt.strftime("%d/%m/%Y"),
                dt.strftime("%d-%m-%Y %H:%M"),
                dt.strftime("%d-%m-%Y"),
                dt.strftime("%d %b %Y"),
                dt.strftime("%d %B %Y"),
                f"{dt.day}/{dt.month}/{dt.year}",
                f"{dt.day}/{dt.month}/{short_year}",
                f"{dt.day}-{dt.month}-{dt.year}",
                f"{dt.day}-{dt.month}-{short_year}",
            ]
        )

    seen: set[str] = set()
    unique_terms: list[str] = []
    for term in terms:
        normalized = str(term).strip().lower()
        if normalized and normalized not in seen:
            seen.add(normalized)
            unique_terms.append(normalized)
    return " ".join(unique_terms)


def _fmt_home_pool_search_text(pool) -> str:
    """Return the general searchable text payload for one home-page pool row."""
    parts = [
        _get_mapping_value(pool, "pool_code"),
        _get_mapping_value(pool, "status"),
        _get_mapping_value(pool, "pipeline"),
        _get_mapping_value(pool, "run_folder_id"),
    ]
    return " ".join(str(part).strip() for part in parts if part).lower()


templates.env.filters["home_pool_search_text"] = _fmt_home_pool_search_text
templates.env.filters["last_run_search_terms"] = _last_run_search_terms
