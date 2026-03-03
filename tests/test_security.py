from __future__ import annotations

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from app.security.csrf import CSRF_COOKIE_NAME, CSRF_HEADER_NAME, ensure_csrf_cookie, require_csrf
from app.security.passwords import hash_password, verify_password


def _make_request(
    method: str = "GET",
    cookies: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
) -> Request:
    raw_headers: list[tuple[bytes, bytes]] = []
    for key, value in (headers or {}).items():
        raw_headers.append((key.lower().encode("latin-1"), value.encode("latin-1")))
    if cookies:
        cookie_line = "; ".join(f"{k}={v}" for k, v in cookies.items())
        raw_headers.append((b"cookie", cookie_line.encode("latin-1")))

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method.upper(),
        "path": "/unit-test",
        "raw_path": b"/unit-test",
        "query_string": b"",
        "scheme": "http",
        "server": ("testserver", 80),
        "client": ("127.0.0.1", 12345),
        "headers": raw_headers,
    }
    return Request(scope)


def test_ensure_csrf_cookie_reuses_existing_cookie() -> None:
    request = _make_request(method="GET", cookies={CSRF_COOKIE_NAME: "existing-token"})
    assert ensure_csrf_cookie(request) == "existing-token"


def test_ensure_csrf_cookie_generates_token_when_missing() -> None:
    request = _make_request(method="GET")
    token = ensure_csrf_cookie(request)
    assert isinstance(token, str)
    assert token


def test_require_csrf_allows_safe_methods() -> None:
    request = _make_request(method="GET")
    require_csrf(request)


def test_require_csrf_rejects_missing_cookie() -> None:
    request = _make_request(method="POST", headers={CSRF_HEADER_NAME: "abc"})
    with pytest.raises(HTTPException) as exc:
        require_csrf(request)
    assert exc.value.status_code == 403
    assert "Missing CSRF cookie" in str(exc.value.detail)


def test_require_csrf_rejects_missing_header() -> None:
    request = _make_request(method="POST", cookies={CSRF_COOKIE_NAME: "abc"})
    with pytest.raises(HTTPException) as exc:
        require_csrf(request)
    assert exc.value.status_code == 403
    assert "Missing CSRF header" in str(exc.value.detail)


def test_require_csrf_rejects_invalid_token() -> None:
    request = _make_request(
        method="PATCH",
        cookies={CSRF_COOKIE_NAME: "abc"},
        headers={CSRF_HEADER_NAME: "xyz"},
    )
    with pytest.raises(HTTPException) as exc:
        require_csrf(request)
    assert exc.value.status_code == 403
    assert "Invalid CSRF token" in str(exc.value.detail)


def test_require_csrf_accepts_matching_cookie_and_header() -> None:
    request = _make_request(
        method="DELETE",
        cookies={CSRF_COOKIE_NAME: "same"},
        headers={CSRF_HEADER_NAME: "same"},
    )
    require_csrf(request)


def test_password_hash_and_verify() -> None:
    hashed = hash_password("correct horse battery staple")
    assert hashed.startswith("$argon2")
    assert verify_password("correct horse battery staple", hashed) is True
    assert verify_password("wrong-password", hashed) is False
