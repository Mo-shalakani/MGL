FROM postgres:16-alpine

# Teaching note:
# - We rely on the app's Python initializer (scripts/init_db.py) to create all tables/views.
# - This SQL file simply ensures the mdx schema exists the first time the DB is initialized.

COPY docker/db/init/00_create_schema.sql /docker-entrypoint-initdb.d/00_create_schema.sql

