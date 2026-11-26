#!/bin/sh
set -e

# Bring the metadata DB up to date (sqlalchemy.url is empty in the example
# ini, so env.py builds it from the POSTGRES_* variables), then start the app.
# Safe with many replicas starting at once: env.py takes a Postgres advisory
# lock, so one migrates and the others wait, then find nothing to do.
cd /app/src/models/db_schemes/pagelore
alembic -c alembic.ini.example upgrade head

cd /app/src
exec "$@"
