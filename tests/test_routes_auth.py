from __future__ import annotations

from collections.abc import Generator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.middleware.sessions import SessionMiddleware
from starlette.staticfiles import StaticFiles

from app.routes import auth as auth_routes
from app.security.passwords import hash_password


class _MappingsResult:
    def __init__(self, row: dict | None):
        self._row = row

    def mappings(self) -> "_MappingsResult":
        return self

    def first(self) -> dict | None:
        return self._row


class _ScalarResult:
    def __init__(self, value):
        self._value = value

    def scalar(self):
        return self._value

    def scalar_one(self):
        return self._value


class FakeAuthDB:
    def __init__(self, *, login_row: dict | None = None, existing_email: bool = False):
        self.login_row = login_row
        self.existing_email = existing_email
        self.commit_calls = 0
        self.calls: list[str] = []

    def execute(self, statement, params=None):
        sql = str(statement)
        self.calls.append(sql)

        if "SELECT id, email, password_hash FROM users WHERE email = :email" in sql:
            return _MappingsResult(self.login_row)
        if "SELECT 1 FROM users WHERE email=:e" in sql:
            return _ScalarResult(1 if self.existing_email else None)
        if "INSERT INTO users" in sql:
            return _ScalarResult(123)
        raise AssertionError(f"Unexpected SQL in test double: {sql}")

    def commit(self) -> None:
        self.commit_calls += 1


@pytest.fixture()
def auth_app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(SessionMiddleware, secret_key="unit-test-secret")
    app.include_router(auth_routes.router)
    app.mount("/static", StaticFiles(directory="static"), name="static")

    @app.get("/", name="home")
    def _home():
        return {"ok": True}

    return app


def test_login_rejects_missing_csrf(auth_app: FastAPI) -> None:
    fake_db = FakeAuthDB()

    def _get_db() -> Generator[FakeAuthDB, None, None]:
        yield fake_db

    auth_app.dependency_overrides[auth_routes.get_db] = _get_db

    with TestClient(auth_app) as client:
        resp = client.post(
            "/login",
            data={"email": "user@example.com", "password": "pw", "csrf_token": "token"},
        )

    assert resp.status_code == 403
    assert resp.json()["detail"] == "CSRF validation failed"


def test_login_invalid_credentials_returns_401_template(auth_app: FastAPI) -> None:
    fake_db = FakeAuthDB(login_row=None)

    def _get_db() -> Generator[FakeAuthDB, None, None]:
        yield fake_db

    auth_app.dependency_overrides[auth_routes.get_db] = _get_db

    with TestClient(auth_app) as client:
        client.cookies.set("csrf_token", "match")
        resp = client.post(
            "/login",
            data={
                "email": "missing@example.com",
                "password": "wrong",
                "csrf_token": "match",
            },
        )

    assert resp.status_code == 401
    assert "Invalid credentials" in resp.text


def test_login_success_redirects_home(auth_app: FastAPI) -> None:
    fake_db = FakeAuthDB(
        login_row={
            "id": 7,
            "email": "user@example.com",
            "password_hash": hash_password("correct-password"),
        }
    )

    def _get_db() -> Generator[FakeAuthDB, None, None]:
        yield fake_db

    auth_app.dependency_overrides[auth_routes.get_db] = _get_db

    with TestClient(auth_app) as client:
        client.cookies.set("csrf_token", "match")
        resp = client.post(
            "/login",
            data={
                "email": "user@example.com",
                "password": "correct-password",
                "csrf_token": "match",
            },
            follow_redirects=False,
        )

    assert resp.status_code == 302
    assert resp.headers["location"].endswith("/")
    assert "csrf_token=" in resp.headers.get("set-cookie", "")


def test_login_allows_header_csrf_token(auth_app: FastAPI) -> None:
    fake_db = FakeAuthDB(
        login_row={
            "id": 9,
            "email": "user@example.com",
            "password_hash": hash_password("correct-password"),
        }
    )

    def _get_db() -> Generator[FakeAuthDB, None, None]:
        yield fake_db

    auth_app.dependency_overrides[auth_routes.get_db] = _get_db

    with TestClient(auth_app) as client:
        client.cookies.set("csrf_token", "cookie-token")
        resp = client.post(
            "/login",
            data={"email": "user@example.com", "password": "correct-password"},
            headers={"X-CSRF-Token": "cookie-token"},
            follow_redirects=False,
        )

    assert resp.status_code == 302
    assert resp.headers["location"].endswith("/")


def test_signup_rejects_invalid_email(auth_app: FastAPI) -> None:
    fake_db = FakeAuthDB()

    def _get_db() -> Generator[FakeAuthDB, None, None]:
        yield fake_db

    auth_app.dependency_overrides[auth_routes.get_db] = _get_db

    with TestClient(auth_app) as client:
        client.cookies.set("csrf_token", "match")
        resp = client.post(
            "/signup",
            data={"email": "invalid-email", "password": "long-enough", "csrf_token": "match"},
        )

    assert resp.status_code == 400
    assert "Enter a valid email" in resp.text


def test_signup_rejects_short_password(auth_app: FastAPI) -> None:
    fake_db = FakeAuthDB()

    def _get_db() -> Generator[FakeAuthDB, None, None]:
        yield fake_db

    auth_app.dependency_overrides[auth_routes.get_db] = _get_db

    with TestClient(auth_app) as client:
        client.cookies.set("csrf_token", "match")
        resp = client.post(
            "/signup",
            data={"email": "new@example.com", "password": "123", "csrf_token": "match"},
        )

    assert resp.status_code == 400
    assert "Password must be at least 6 characters" in resp.text


def test_signup_rejects_duplicate_email(auth_app: FastAPI) -> None:
    fake_db = FakeAuthDB(existing_email=True)

    def _get_db() -> Generator[FakeAuthDB, None, None]:
        yield fake_db

    auth_app.dependency_overrides[auth_routes.get_db] = _get_db

    with TestClient(auth_app) as client:
        client.cookies.set("csrf_token", "match")
        resp = client.post(
            "/signup",
            data={"email": "exists@example.com", "password": "long-enough", "csrf_token": "match"},
        )

    assert resp.status_code == 409
    assert "Email already registered" in resp.text


def test_signup_success_redirects_and_commits(auth_app: FastAPI) -> None:
    fake_db = FakeAuthDB(existing_email=False)

    def _get_db() -> Generator[FakeAuthDB, None, None]:
        yield fake_db

    auth_app.dependency_overrides[auth_routes.get_db] = _get_db

    with TestClient(auth_app) as client:
        client.cookies.set("csrf_token", "match")
        resp = client.post(
            "/signup",
            data={"email": "created@example.com", "password": "long-enough", "csrf_token": "match"},
            follow_redirects=False,
        )

    assert resp.status_code == 302
    assert resp.headers["location"].endswith("/")
    assert fake_db.commit_calls == 1
