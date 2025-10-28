"""
Jinja2 templates environment.

Teaching note:
- Keep template setup in one place for reuse across routers.
"""
from __future__ import annotations

from fastapi.templating import Jinja2Templates

templates = Jinja2Templates(directory="templates")

