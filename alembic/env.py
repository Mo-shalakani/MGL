"""Alembic environment configuration for MarsGenLab.

Teaching note:
- We keep Alembic independent from app startup, but reuse app config to source
  DATABASE_URL so one env var drives both runtime and migrations.
- This project uses mostly SQL-first schema management. We still get value from
  Alembic as a migration runner (versioning + ordered execution).
"""
from __future__ import annotations

from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool

from app.config import get_settings


config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)


def _database_url() -> str:
    settings = get_settings()
    return settings.database_url


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode."""
    context.configure(
        url=_database_url(),
        target_metadata=None,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        include_schemas=True,
        version_table_schema="mdx",
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode."""
    connectable = create_engine(
        _database_url(),
        poolclass=pool.NullPool,
        connect_args={"options": "-c search_path=mdx,public"},
    )

    with connectable.connect() as connection:
        connection.exec_driver_sql("SET search_path TO mdx, public")
        context.configure(
            connection=connection,
            target_metadata=None,
            include_schemas=True,
            version_table_schema="mdx",
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
