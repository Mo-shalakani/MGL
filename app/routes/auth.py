from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request, Response, status
from fastapi.responses import RedirectResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from ..db import get_db
from ..security.passwords import verify_password, hash_password
from ..security.csrf import ensure_csrf_cookie, CSRF_COOKIE_NAME
from ..security.auth import set_user_session, clear_user_session, get_current_user


router = APIRouter(tags=["auth"])


@router.get("/login")
def login_form(request: Request, user = Depends(get_current_user)):
    # If already logged in, redirect to home
    if user:
        return RedirectResponse(url=str(request.url_for("home")), status_code=status.HTTP_302_FOUND)
    # Ensure CSRF cookie exists for the login POST
    csrf_token = ensure_csrf_cookie(request)
    from ..templates import templates
    response = templates.TemplateResponse("login.html", {"request": request, "csrf_token": csrf_token})
    # Expose the CSRF cookie to the browser so it can be sent back in the header
    response.set_cookie(CSRF_COOKIE_NAME, csrf_token, httponly=False, samesite="Lax")
    return response


@router.post("/login")
def login(
    request: Request,
    response: Response,
    email: str = Form(...),
    password: str = Form(...),
    csrf_token: str | None = Form(None),
    db: Session = Depends(get_db),
):
    # Teaching note: CSRF verification allows header OR form token to match the cookie.
    cookie_token = request.cookies.get(CSRF_COOKIE_NAME)
    header_token = request.headers.get("X-CSRF-Token")
    candidate = header_token or csrf_token
    if not cookie_token or not candidate or cookie_token != candidate:
        from fastapi import HTTPException
        raise HTTPException(status_code=403, detail="CSRF validation failed")

    row = db.execute(
        text("SELECT id, email, password_hash FROM users WHERE email = :email"),
        {"email": email},
    ).mappings().first()
    if not row or not verify_password(password, row["password_hash"]):
        from ..templates import templates
        csrf_token = ensure_csrf_cookie(request)
        resp = templates.TemplateResponse(
            "login.html",
            {"request": request, "error": "Invalid credentials", "csrf_token": csrf_token},
            status_code=status.HTTP_401_UNAUTHORIZED,
        )
        resp.set_cookie(CSRF_COOKIE_NAME, csrf_token, httponly=False, samesite="Lax")
        return resp

    set_user_session(request, user_id=row["id"])
    # After login, rotate CSRF
    
    new_token = ensure_csrf_cookie(request)
    response = RedirectResponse(url=str(request.url_for("home")), status_code=status.HTTP_302_FOUND)
    response.set_cookie(CSRF_COOKIE_NAME, new_token, httponly=False, samesite="Lax")
    return response


@router.post("/logout")
def logout(request: Request):
    clear_user_session(request)
    return RedirectResponse(url=str(request.url_for("login_form")), status_code=status.HTTP_302_FOUND)


@router.post("/signup")
def signup(
    request: Request,
    email: str = Form(...),
    password: str = Form(...),
    csrf_token: str | None = Form(None),
    db: Session = Depends(get_db),
):
    # CSRF validation (header or form)
    cookie_token = request.cookies.get(CSRF_COOKIE_NAME)
    header_token = request.headers.get("X-CSRF-Token")
    candidate = header_token or csrf_token
    if not cookie_token or not candidate or cookie_token != candidate:
        from fastapi import HTTPException
        raise HTTPException(status_code=403, detail="CSRF validation failed")

    # Basic normalization/validation
    email = (email or "").strip().lower()
    if not email or "@" not in email:
        from ..templates import templates
        csrf_token = ensure_csrf_cookie(request)
        resp = templates.TemplateResponse(
            "login.html",
            {"request": request, "csrf_token": csrf_token, "signup_error": "Enter a valid email"},
            status_code=status.HTTP_400_BAD_REQUEST,
        )
        resp.set_cookie(CSRF_COOKIE_NAME, csrf_token, httponly=False, samesite="Lax")
        return resp
    if not password or len(password) < 6:
        from ..templates import templates
        csrf_token = ensure_csrf_cookie(request)
        resp = templates.TemplateResponse(
            "login.html",
            {"request": request, "csrf_token": csrf_token, "signup_error": "Password must be at least 6 characters"},
            status_code=status.HTTP_400_BAD_REQUEST,
        )
        resp.set_cookie(CSRF_COOKIE_NAME, csrf_token, httponly=False, samesite="Lax")
        return resp

    # Check existing
    exists = db.execute(text("SELECT 1 FROM users WHERE email=:e"), {"e": email}).scalar()
    if exists:
        from ..templates import templates
        csrf_token = ensure_csrf_cookie(request)
        resp = templates.TemplateResponse(
            "login.html",
            {"request": request, "csrf_token": csrf_token, "signup_error": "Email already registered"},
            status_code=status.HTTP_409_CONFLICT,
        )
        resp.set_cookie(CSRF_COOKIE_NAME, csrf_token, httponly=False, samesite="Lax")
        return resp

    # Create user (non-admin)
    ph = hash_password(password)
    user_id = db.execute(
        text("INSERT INTO users (email, password_hash, is_admin, is_anonymous) VALUES (:e, :p, FALSE, FALSE) RETURNING id"),
        {"e": email, "p": ph},
    ).scalar_one()
    db.commit()

    # Log them in
    set_user_session(request, user_id=user_id)
    token = ensure_csrf_cookie(request)
    resp = RedirectResponse(url=str(request.url_for("home")), status_code=status.HTTP_302_FOUND)
    resp.set_cookie(CSRF_COOKIE_NAME, token, httponly=False, samesite="Lax")
    return resp
