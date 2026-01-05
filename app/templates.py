"""
Jinja2 templates environment.

Teaching note:
- Keep template setup in one place for reuse across routers.
"""
from __future__ import annotations

from fastapi.templating import Jinja2Templates
from datetime import datetime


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
