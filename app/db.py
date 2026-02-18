"""
Database engine and session management (SQLAlchemy 2.x, sync mode)

Teaching note:
- Keep DB access predictable: one engine, a scoped session factory, and a FastAPI
  dependency that yields a short-lived Session per request.
- We set the PostgreSQL search_path to `mdx, public` to align with our schema.
- For early iterations, prefer simple SQL and explicit transactions for clarity.
"""
from __future__ import annotations

from contextlib import contextmanager
from typing import Generator

from sqlalchemy import create_engine, text, event
from sqlalchemy.orm import sessionmaker, Session

from .config import get_settings


settings = get_settings()

# Create a SQLAlchemy Engine.
# psycopg (v3) accepts an 'options' connection arg to set search_path at connect time.
engine = create_engine(
    settings.database_url,
    echo=settings.sql_echo,
    pool_pre_ping=True,
    connect_args={"options": "-c search_path=mdx,public"},
)

# Session factory: expire_on_commit=False keeps loaded attributes usable after commit,
# which tends to be friendlier in web apps.
SessionLocal = sessionmaker(bind=engine, class_=Session, autoflush=False, autocommit=False, expire_on_commit=False)


@contextmanager
def session_scope() -> Generator[Session, None, None]:
    """Provide a transactional scope around a series of operations.

    Teaching note:
    - Use this when performing grouped writes that must commit/rollback together.
    - Always log/emit audit entries within the same transaction.
    """
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency that yields a DB session per request."""
    db = SessionLocal()
    try:
        # Safety: ensure search_path even if connect args are skipped in some envs
        db.execute(text("SET search_path TO mdx, public;"))
        yield db
    except Exception:
        # Ensure the connection is returned to a clean state for pooling.
        db.rollback()
        raise
    finally:
        db.close()
