"""
Authentication helpers and dependencies.

Teaching note:
- Minimal cookie-based session auth using Starlette SessionMiddleware.
- We store only the user_id in the signed cookie session for simplicity.
- All non-login routes should require authentication.
"""
from __future__ import annotations

from typing import Optional, Dict, Any

from fastapi import Depends, Request, HTTPException, status
from sqlalchemy import text
from sqlalchemy.orm import Session

from ..db import get_db


SESSION_USER_KEY = "user_id"


def set_user_session(request: Request, user_id: int) -> None:
    request.session[SESSION_USER_KEY] = user_id


def clear_user_session(request: Request) -> None:
    request.session.pop(SESSION_USER_KEY, None)


def get_current_user(
    request: Request,
    db: Session = Depends(get_db),
) -> Optional[Dict[str, Any]]:
    """Load the current user from session if present.

    Teaching note:
    - We return a minimal dict; later, define a Pydantic model or ORM mapping.
    """
    user_id = request.session.get(SESSION_USER_KEY)
    if not user_id:
        return None
    row = db.execute(
        text("SELECT id, email, first_name, last_name, is_admin FROM users WHERE id = :id"),
        {"id": user_id},
    ).mappings().first()
    return dict(row) if row else None


def require_auth(user = Depends(get_current_user)):
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")
    return user

