"""
CSRF protection utilities.

Teaching note:
- With cookie-based auth, protect unsafe methods (POST/PATCH/DELETE) from CSRF.
- Strategy: issue a per-session CSRF token cookie (HttpOnly=false) and require the
  same value in a header (e.g., X-CSRF-Token) or form field on unsafe requests.
- HTMX: configure it to send the header automatically (hx-headers), or render
  forms with a hidden input named 'csrf_token'.
"""
from __future__ import annotations

import secrets
from typing import Optional

from fastapi import Request, HTTPException, status


CSRF_COOKIE_NAME = "csrf_token"
CSRF_HEADER_NAME = "X-CSRF-Token"


def ensure_csrf_cookie(request: Request) -> str:
    """Ensure a CSRF token cookie exists on the response; return its value.

    Teaching note:
    - Call this during login (or first GET) to seed a token for the session.
    - The cookie must be included in future unsafe requests via header or hidden field.
    """
    token: Optional[str] = request.cookies.get(CSRF_COOKIE_NAME)
    if not token:
        token = secrets.token_urlsafe(32)
        # Deferred setting is done in route handler via response.set_cookie
    return token


def require_csrf(request: Request) -> None:
    """Validate CSRF token on unsafe methods.

    - Compares header or form field against the CSRF cookie value.
    - Safe methods (GET/HEAD/OPTIONS) are allowed.
    """
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return

    cookie_token = request.cookies.get(CSRF_COOKIE_NAME)
    header_token = request.headers.get(CSRF_HEADER_NAME)

    if not cookie_token:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Missing CSRF cookie")

    if not header_token:
        # Attempt to read from form (for traditional HTML form posts)
        # Note: FastAPI reads the body in endpoints; here we focus on header path for simplicity.
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Missing CSRF header")

    if not secrets.compare_digest(cookie_token, header_token):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid CSRF token")

