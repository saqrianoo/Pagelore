from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.concurrency import run_in_threadpool
import uvicorn
from utils import metrics, tracing
from utils.config import get_settings
from utils.logs import configure_logging
from utils.openapi import openapi_with_file_pickers
from utils.telemetry import instrument_engine
from controllers import AuthController, JobWorker
from models import ApiKeyModel, JobModel, KeywordIndexModel, ProjectModel
from contextlib import ExitStack, asynccontextmanager
from routes import (access_router, auth_router, base_router, data_router, embeddings_router,
                    evaluation_router, graph_router, ingest_router, jobs_router, llm_router,
                    projects_router, rerank_router, retrieval_router, vectordb_router)
from routes.dependencies import build_job_controller
from routes.mcp_server import MCP_PATH, MCPEndpoint, run_mcp
from routes.observability import ObservabilityMiddleware, metrics_router
from stores.embeddings.EmbeddingProviderFactory import EmbeddingProviderFactory
from stores.llm.LLMProviderFactory import LLMProviderFactory
from stores.rerankers.RerankerProviderFactory import RerankerProviderFactory
from sqlalchemy import create_engine, inspect
from sqlalchemy.engine import URL
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker
from stores.vectordb.VectorDBProviderFactory import VectorDBProviderFactory
import logging
import os
import sys

logger = logging.getLogger("pagelore")


def check_metadata_db(engine):
    """Fail startup, with a readable message, if the metadata DB is
    unreachable or its tables were not created yet."""
    try:
        with engine.connect() as connection:
            migrated = inspect(connection).has_table("alembic_version")
    except OperationalError as error:
        raise ConnectionError(
            f"Can not connect to the metadata DB at "
            f"{engine.url.render_as_string(hide_password=True)}: {error.orig}. "
            "Is Postgres running? (docker compose -f docker/docker-compose.yml up -d postgres)"
        ) from None
    if not migrated:
        raise RuntimeError(
            "The metadata DB has no tables yet: run `alembic upgrade head` in "
            "src/models/db_schemes/pagelore (see its README)."
        )


def check_authentication(settings, db_client):
    """With AUTH_ENABLED, fail startup unless an admin can get in (an
    ADMIN_API_KEY or an admin key in the DB); without it, warn."""
    if not settings.AUTH_ENABLED:
        logger.warning("Authentication is off (AUTH_ENABLED=false): anyone who can reach the "
                       "API can use all of it.")
        if settings.ADMIN_API_KEY:
            logger.warning("ADMIN_API_KEY is set but not used: AUTH_ENABLED is false.")
        return
    auth = AuthController(api_key_model=ApiKeyModel.create_instance(db_client=db_client),
                          project_model=ProjectModel.create_instance(db_client=db_client))
    way_in = auth.check_setup(settings.ADMIN_API_KEY)
    logger.info(f"Authentication is on: requests need an API key (admin access: {way_in}).")


def make_job_worker(app: FastAPI, settings=None) -> JobWorker:
    """The background job worker, running jobs with the app's clients."""
    settings = settings or get_settings()
    return JobWorker(job_model=JobModel.create_instance(db_client=app.state.db_client),
                     make_controller=lambda: build_job_controller(app.state),
                     settings=settings,
                     keyword_index=KeywordIndexModel.create_instance(
                         app.state.db_client, settings.KEYWORD_INDEX_MERGE_CHUNKS))


async def stop_job_worker(app: FastAPI) -> None:
    """Stop the app's job worker (if any) at shutdown. ``stop`` waits for
    running jobs (seconds), so it runs in a thread, not on the event loop."""
    worker = getattr(app.state, "job_worker", None)
    if worker is not None:
        await run_in_threadpool(worker.stop)


def limit_openmp_on_macos(settings, environ=None, platform=None) -> bool:
    """On macOS, FAISS and Milvus Lite (which runs FAISS in the server
    process) bring their own copy of the OpenMP runtime next to PyTorch's;
    with several threads the copies crash the server (a segmentation fault)
    on the first indexing request. One OpenMP thread avoids it. Runs before
    any of them is loaded; an OMP_NUM_THREADS already set is kept."""
    environ = os.environ if environ is None else environ
    platform = sys.platform if platform is None else platform
    backend = (settings.VECTOR_DB_BACKEND or "").upper()
    milvus_lite = backend == "MILVUS" and not settings.VECTOR_DB_URL
    if platform != "darwin" or not (backend == "FAISS" or milvus_lite) \
            or "OMP_NUM_THREADS" in environ:
        return False
    environ["OMP_NUM_THREADS"] = "1"
    logger.info("OMP_NUM_THREADS=1 on macOS with %s: several OpenMP threads crash it",
                "Milvus Lite" if milvus_lite else "FAISS")
    return True


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup: one client of each kind for the whole app, shared by every
    # request. Misconfiguration, an unreachable service or a missing model
    # fails startup instead of the first request.
    settings = get_settings()
    configure_logging(settings)
    limit_openmp_on_macos(settings)

    # ExitStack disconnects whatever was connected, in reverse order, on
    # shutdown or when a later step fails during startup.
    with ExitStack() as stack:
        # Tracing first (off by default), so startup's own calls are traced.
        stack.callback(tracing.setup_tracing(settings))
        # Metadata DB: one engine (connection pool) for the app; models open
        # their sessions from db_client. Tables come from the Alembic
        # migrations (models/db_schemes/pagelore/README).
        postgres_conn = URL.create(
            "postgresql+psycopg",
            username=settings.POSTGRES_USERNAME,
            password=settings.POSTGRES_PASSWORD,
            host=settings.POSTGRES_HOST,
            port=settings.POSTGRES_PORT,
            database=settings.POSTGRES_MAIN_DATABASE,
        )
        # pre_ping replaces connections dropped by a Postgres restart.
        db_engine = create_engine(postgres_conn, pool_pre_ping=True)
        stack.callback(db_engine.dispose)
        # Every SQL statement is timed (and traced); /metrics reads the pool,
        # the job queue and the document counts from it.
        instrument_engine(db_engine)
        stack.callback(metrics.register_collector(metrics.DatabaseCollector(db_engine)))
        check_metadata_db(db_engine)
        app.state.db_engine = db_engine
        app.state.db_client = sessionmaker(db_engine, expire_on_commit=False)
        logger.info(f"Connected to metadata DB: {postgres_conn.host}:"
                    f"{postgres_conn.port}/{postgres_conn.database}")

        check_authentication(settings, app.state.db_client)

        vectordb_client = VectorDBProviderFactory(config=settings).create(
            provider=settings.VECTOR_DB_BACKEND
        )
        vectordb_client.connect()
        stack.callback(vectordb_client.disconnect)
        app.state.vectordb_client = vectordb_client
        logger.info(f"Connected to vector DB: {settings.VECTOR_DB_BACKEND}")

        embedding_client = EmbeddingProviderFactory(config=settings).create(
            provider=settings.EMBEDDING_PROVIDER
        )
        embedding_client.connect()
        stack.callback(embedding_client.disconnect)
        # Loads the model / probes the API once, so the dimension is known up front.
        embedding_client.get_dimension()
        app.state.embedding_client = embedding_client
        logger.info(
            f"Embedding model: {embedding_client.provider_name} "
            f"'{embedding_client.model_name}' ({embedding_client.get_dimension()}-d)"
        )

        # Optional reranker (RERANKER_PROVIDER empty = none). Local models
        # load here; hosted APIs are first called by a request.
        app.state.reranker_client = None
        app.state.rerank_by_default = False
        if settings.RERANKER_PROVIDER:
            reranker_client = RerankerProviderFactory(config=settings).create(
                provider=settings.RERANKER_PROVIDER
            )
            reranker_client.connect()
            stack.callback(reranker_client.disconnect)
            app.state.reranker_client = reranker_client
            app.state.rerank_by_default = settings.RERANK_BY_DEFAULT
            logger.info(
                f"Reranker: {reranker_client.provider_name} '{reranker_client.model_name}'"
                f"{' (used by default)' if settings.RERANK_BY_DEFAULT else ''}"
            )
        elif settings.RERANK_BY_DEFAULT:
            logger.warning("RERANK_BY_DEFAULT is set but RERANKER_PROVIDER is empty: "
                           "results are not reranked.")

        # Optional LLM for internal work (LLM_PROVIDER empty = none). Only
        # the client is created here; the model is first called by a job.
        app.state.llm_client = None
        if settings.LLM_PROVIDER:
            llm_client = LLMProviderFactory(config=settings).create(
                provider=settings.LLM_PROVIDER
            )
            llm_client.connect()
            stack.callback(llm_client.disconnect)
            app.state.llm_client = llm_client
            logger.info(f"LLM: {llm_client.provider_name} '{llm_client.model_name}'")

        metrics.set_build_info(settings, embedding=embedding_client,
                               reranker=app.state.reranker_client, llm=app.state.llm_client)
        metrics.JOB_WORKERS.set(max(0, settings.JOB_WORKERS))

        # Background jobs (JOB_WORKERS=0: this process only queues them).
        # Stopped first at shutdown, while the clients are still connected.
        app.state.job_worker = None
        if settings.JOB_WORKERS > 0:
            worker = make_job_worker(app, settings)
            worker.start()
            stack.callback(worker.stop)  # (if startup fails after this)
            app.state.job_worker = worker
        else:
            logger.info("Background jobs: JOB_WORKERS=0, so jobs queued here wait for another "
                        "process to run them.")

        try:
            # The MCP server (/mcp) runs while the app runs.
            async with run_mcp(app, settings):
                yield
        finally:
            # Shutdown: stop the job worker (off the event loop) while the
            # clients are still connected; then the ExitStack disconnects
            # everything (its worker.stop finds it already stopped).
            await stop_job_worker(app)
    logger.info("Stopped the job worker; disconnected from the vector DB, embedding provider, "
                "reranker, LLM and metadata DB")


app = FastAPI(lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Request-ID"],
)
# Outermost: request ids, metrics, traces and the access log cover everything.
app.add_middleware(ObservabilityMiddleware)

app.include_router(base_router)
app.include_router(auth_router)
app.include_router(access_router)
app.include_router(vectordb_router)
app.include_router(embeddings_router)
app.include_router(projects_router)
app.include_router(ingest_router)
app.include_router(data_router)
app.include_router(retrieval_router)
app.include_router(rerank_router)
app.include_router(llm_router)
app.include_router(evaluation_router)
app.include_router(jobs_router)
app.include_router(graph_router)
# Prometheus metrics (not in the OpenAPI schema).
app.include_router(metrics_router)
# MCP for AI agents (Streamable HTTP); not in the OpenAPI schema.
app.add_route(MCP_PATH, MCPEndpoint(), methods=["GET", "POST", "DELETE"],
              include_in_schema=False)

# File pickers instead of text boxes for uploads on the /docs page.
app.openapi = openapi_with_file_pickers(app)

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8000)
