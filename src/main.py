from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
import uvicorn
from utils.config import get_settings
from contextlib import asynccontextmanager
from routes import base_router, vectordb_router
from stores.vectordb.VectorDBProviderFactory import VectorDBProviderFactory
import logging

logger = logging.getLogger("uvicorn.error")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup
    settings = get_settings()

    # One vector DB client for the whole app, shared by every request.
    # Misconfiguration or an unreachable DB fails startup instead of the first request.
    vectordb_factory = VectorDBProviderFactory(config=settings)
    vectordb_client = vectordb_factory.create(provider=settings.VECTOR_DB_BACKEND)
    vectordb_client.connect()
    app.state.vectordb_client = vectordb_client
    logger.info(f"Connected to vector DB: {settings.VECTOR_DB_BACKEND}")

    try:
        yield
    finally:
        # Shutdown
        vectordb_client.disconnect() 
        logger.info("Disconnected from vector DB")


app = FastAPI(lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(base_router)
app.include_router(vectordb_router)

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8000)
