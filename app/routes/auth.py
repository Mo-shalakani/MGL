from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request, Response, status
from fastapi.responses import RedirectResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from ..db import get_db
from ..security.passwords import verify_password
from ..security.csrf import ensure_csrf_cookie, CSRF_COOKIE_NAME
from ..security.auth import set_user_session, clear_user_session, get_current_user


router = APIRouter(tags=["auth"])


@router.get("/login")
def login_form(request: Request, user = Depends(get_current_user)):
    # If already logged in, redirect to home
    if user:
        return RedirectResponse(url="/", status_code=status.HTTP_302_FOUND)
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
        from ..security.csrf import ensure_csrf_cookie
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
    response = RedirectResponse(url="/", status_code=status.HTTP_302_FOUND)
    response.set_cookie(CSRF_COOKIE_NAME, new_token, httponly=False, samesite="Lax")
    return response


@router.post("/logout")
def logout(request: Request):
    clear_user_session(request)
    return RedirectResponse(url="/login", status_code=status.HTTP_302_FOUND)
