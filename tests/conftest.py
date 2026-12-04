"""Shared fixtures.

Unit tests need nothing. Integration tests (``tests/integration``) need a
throwaway Postgres database: set ``PAGELORE_TEST_DATABASE_URL``, e.g.
``postgresql+psycopg://pagelore:secret@127.0.0.1:5544/pagelore_test``. Its
tables are migrated with Alembic and truncated before every test, so the
database name must contain "test". Without the variable they are skipped.

The app runs with an embedded Qdrant in a temporary folder and a fake
embedding model (word hashing), so no server, API key or model download is
needed.
"""
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"

# Settings the app requires; the values matter only for the integration tests,
# which give the app its clients directly (the lifespan is not run).
os.environ.setdefault("APP_NAME", "pagelore-tests")
os.environ.setdefault("APP_VERSION", "0.0.0")
os.environ.setdefault("POSTGRES_USERNAME", "unused")
os.environ.setdefault("POSTGRES_PASSWORD", "unused")
os.environ["VECTOR_DB_BACKEND"] = "QDRANT"
os.environ["FILE_MAX_SIZE_MB"] = "5"
os.environ["ARCHIVE_MAX_FILES"] = "50"
# Crawls in tests need no politeness pause.
os.environ["URL_CRAWL_DELAY_MS"] = "0"
os.environ["URL_ALLOW_PRIVATE_NETWORKS"] = "false"
os.environ.pop("S3_BUCKETS", None)
# Authentication is off unless a test turns it on (a developer's .env may set it).
os.environ["AUTH_ENABLED"] = "false"
# Tests run background jobs themselves (api.run_jobs), never in threads.
os.environ["JOB_WORKERS"] = "0"
os.environ.pop("ADMIN_API_KEY", None)

from fakes import make_fake_reranker, make_hash_embedder, write_pdf  # noqa: E402

TEST_DATABASE_ENV = "PAGELORE_TEST_DATABASE_URL"
TABLES = ("projects, documents, parent_chunks, chunks, collections, api_keys, jobs, "
          "access_groups, access_group_members, graph_entities, graph_mentions, "
          "graph_relations, graph_chunks")


@pytest.fixture
def make_reranker():
    """``make_reranker(scorer)``: a fake reranker, scoring with ``scorer(query, text)``
    (default: the share of query words in the text)."""
    return make_fake_reranker


@pytest.fixture
def make_embedder():
    """``make_embedder("hash-v2")``: a fake embedding model with another name."""
    return make_hash_embedder


# ------------------------- test files -------------------------

SAMPLE_TEXTS = {
    "notes.txt": "Pagelore notes.\n\nFirst paragraph about retrieval augmented generation. "
                 "It has two sentences.\n\n"
                 "Second paragraph: chunking matters for search quality.\n",
    "guide.md": "# Guide\n\nIntro text.\n\n## Install\n\nRun `uv sync` to install.\n\n"
                "## Usage\n\n### Upload\n\nPOST a file to the documents endpoint.\n\n"
                "### Search\n\nAsk a question and retrieve the best chunks.\n",
    "people.csv": "name,city,role\nAda,London,engineer\nAlan,Manchester,scientist\n"
                  "Grace,Arlington,admiral\nLinus,Helsinki,developer\n",
    "records.json": '[{"id": 1, "title": "alpha record", "tags": ["a", "b"]}, '
                    '{"id": 2, "title": "beta record", "tags": []}]',
    "semi.csv": "a;b\n1;2\n3;4\n",
    "people.tsv": "name\tage\nAda\t36\nAlan\t41\n",
}

PDF_PAGES = ["Page one: introduction to retrieval.\nSecond line of page one.",
             "Page two: embeddings and vector search.",
             "Page three: conclusion and references."]


@pytest.fixture(scope="session")
def sample_files(tmp_path_factory) -> Path:
    import tarfile
    import zipfile

    folder = tmp_path_factory.mktemp("files")
    for name, text in SAMPLE_TEXTS.items():
        (folder / name).write_text(text)
    write_pdf(folder / "paper.pdf", PDF_PAGES)
    with zipfile.ZipFile(folder / "bundle.zip", "w") as archive:
        archive.write(folder / "notes.txt", "docs/notes.txt")
        archive.write(folder / "people.csv", "data/people.csv")
        archive.writestr("__MACOSX/._junk", "junk")
        archive.writestr("../evil.txt", "evil")
    with tarfile.open(folder / "bundle.tar.gz", "w:gz") as archive:
        archive.add(folder / "guide.md", "guide.md")
        archive.add(folder / "records.json", "nested/records.json")
    return folder


# ------------------------- app with Postgres -------------------------

@pytest.fixture(scope="session")
def pg_engine():
    url = os.environ.get(TEST_DATABASE_ENV)
    if not url:
        pytest.skip(f"{TEST_DATABASE_ENV} is not set (integration tests need a throwaway "
                    "Postgres database)")
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine
    from sqlalchemy.engine import make_url

    database = make_url(url).database or ""
    if "test" not in database:
        pytest.exit(f"Refusing to use database '{database}': the tests truncate its tables, "
                    "so its name must contain 'test'.", returncode=2)

    migrations = SRC / "models" / "db_schemes" / "pagelore"
    config = Config()
    config.set_main_option("script_location", str(migrations / "alembic"))
    config.set_main_option("prepend_sys_path", str(migrations))
    config.set_main_option("path_separator", "os")
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    command.upgrade(config, "head")

    engine = create_engine(url, pool_pre_ping=True)
    yield engine
    engine.dispose()


@pytest.fixture
def app_env(pg_engine, tmp_path, monkeypatch):
    """The app wired to the test database, an embedded Qdrant and the fake
    embedder; empty tables. ``env.client`` is a TestClient."""
    from fastapi.testclient import TestClient
    from sqlalchemy import text
    from sqlalchemy.orm import sessionmaker

    import main
    from controllers import BaseController
    from stores.vectordb.providers.QdrantDBProvider import QdrantDBProvider

    with pg_engine.begin() as connection:
        connection.execute(text(f"TRUNCATE {TABLES} RESTART IDENTITY CASCADE"))

    files_dir = tmp_path / "files"
    jobs_dir = tmp_path / "jobs"
    original_init = BaseController.__init__

    def init(self):
        original_init(self)
        self.files_dir = str(files_dir)
        self.jobs_dir = str(jobs_dir)

    monkeypatch.setattr(BaseController, "__init__", init)

    vectordb = QdrantDBProvider(distance_method="cosine", db_path=str(tmp_path / "qdrant"))
    vectordb.connect()
    embedder = make_hash_embedder()
    app = main.app
    saved = {key: getattr(app.state, key, None)
             for key in ("db_client", "vectordb_client", "embedding_client", "reranker_client",
                         "rerank_by_default", "web_transport", "s3_client", "job_worker",
                         "llm_client")}
    app.state.db_client = sessionmaker(pg_engine, expire_on_commit=False)
    app.state.vectordb_client = vectordb
    app.state.embedding_client = embedder
    app.state.reranker_client = None  # tests that rerank set one
    app.state.rerank_by_default = False
    app.state.web_transport = None  # tests that fetch pages set an httpx.MockTransport
    app.state.s3_client = None      # tests that read S3 set a FakeS3
    app.state.job_worker = None     # tests run jobs with api.run_jobs()
    app.state.llm_client = None     # tests that use an LLM set a fake one

    env = SimpleNamespace(app=app, client=TestClient(app), engine=pg_engine, vectordb=vectordb,
                          embedder=embedder, files_dir=files_dir, jobs_dir=jobs_dir,
                          tmp_path=tmp_path)
    try:
        yield env
    finally:
        for key, value in saved.items():
            setattr(app.state, key, value)
        vectordb.disconnect()
