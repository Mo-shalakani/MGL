from __future__ import annotations

import sys
from pathlib import Path

from fastapi import HTTPException
from starlette.requests import Request

# Ensure the repository root is importable as a module root during tests.
ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


def make_request(
    method: str = "GET",
    cookies: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
) -> Request:
    """Build a lightweight Starlette Request for unit testing helper functions."""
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


def assert_http_exception(exc: HTTPException, status_code: int, detail_substring: str) -> None:
    assert exc.status_code == status_code
    assert detail_substring in str(exc.detail)
