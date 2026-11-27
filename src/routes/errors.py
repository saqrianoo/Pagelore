import logging
from contextlib import contextmanager

from fastapi import HTTPException, status

from controllers import (
    CollectionNotFoundError,
    DocumentBusyError,
    DocumentNotFoundError,
    EmbeddingModelMismatchError,
    FileTooLargeError,
    IndexNotReadyError,
    ProcessingError,
    ProjectExistsError,
    ProjectNotFoundError,
    ReindexConflictError,
    UnknownTextSearchLanguageError,
    UnregisteredCollectionError,
)
from stores.chunking.splitting import ChunkingError
from stores.embeddings.EmbeddingInterface import EmbeddingError
from stores.loaders.LoaderInterface import LoaderError

logger = logging.getLogger("uvicorn.error")


@contextmanager
def ingestion_http_errors(action: str):
    """Map project / document / ingestion errors to HTTP errors."""
    try:
        yield
    except HTTPException:
        raise
    except (ProjectNotFoundError, DocumentNotFoundError, CollectionNotFoundError) as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except (ProjectExistsError, DocumentBusyError, UnregisteredCollectionError,
            EmbeddingModelMismatchError, ReindexConflictError, IndexNotReadyError) as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except FileTooLargeError as e:
        raise HTTPException(status_code=status.HTTP_413_CONTENT_TOO_LARGE, detail=str(e))
    except (LoaderError, ChunkingError, ProcessingError, UnknownTextSearchLanguageError) as e:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(e))
    except EmbeddingError as e:
        logger.error(f"{action}: {e}")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="The embedding provider failed; see the server logs.",
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        logger.exception(f"{action}: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"{action} failed.",
        )
