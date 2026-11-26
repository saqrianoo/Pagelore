-- Runs once, when the Postgres volume is first initialized.
-- pgvector, for VECTOR_DB_BACKEND=PGVECTOR.
CREATE EXTENSION IF NOT EXISTS vector;
