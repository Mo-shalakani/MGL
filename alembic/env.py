import os
from logging.config import fileConfig

from sqlalchemy import engine_from_config, pool
from alembic import context

# this is the Alembic Config object, which provides
# access to the values within the .ini file in use.
config = context.config

# Interpret the config file for Python logging.
# This line sets up loggers basically.
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# Allow DATABASE_URL from environment to override .ini
db_url = os.getenv("DATABASE_URL")
if db_url:
    config.set_main_option("sqlalchemy.url", db_url)

# We’re not using autogenerate in this scaffold, so no target_metadata.
target_metadata = None


def _configure_offline() -> None:
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        include_schemas=True,
        version_table_schema="mdx",
    )

    with context.begin_transaction():
        # Ensure objects are created under the mdx schema
        context.execute("SET search_path TO mdx, public;")
        context.run_migrations()


def _configure_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        # Place Alembic version table inside mdx schema and set search path for this session
        connection.execute("SET search_path TO mdx, public;")
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            include_schemas=True,
            version_table_schema="mdx",
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    _configure_offline()
else:
    _configure_online()

