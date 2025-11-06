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
