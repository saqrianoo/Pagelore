import logging
from contextlib import contextmanager

from fastapi import HTTPException, status

from controllers import (
    AccessDeniedError,
    ApiKeyNotFoundError,
    CollectionNotFoundError,
    DocumentBusyError,
    DocumentNotFoundError,
    EmbeddingModelMismatchError,
    EntityNotFoundError,
    FileTooLargeError,
    GraphBuildRunningError,
    GraphNotEnabledError,
    GroupNotFoundError,
    IndexNotReadyError,
    LLMNotConfiguredError,
    ProcessingError,
    ProjectExistsError,
    ProjectNotFoundError,
    ReindexConflictError,
    RerankerNotConfiguredError,
    UnknownTextSearchLanguageError,
    UnregisteredCollectionError,
)
from stores.chunking.splitting import ChunkingError
from stores.embeddings.EmbeddingInterface import EmbeddingError
from stores.graph.gliner_extractor import GlinerModelError, GlinerNotInstalledError
from stores.llm.LLMInterface import LLMError
from stores.loaders.LoaderInterface import LoaderError
from stores.rerankers.RerankerInterface import RerankerError
from stores.sources.SourceErrors import (SourceError, SourceMissingError, SourceNotAllowedError,
                                        SourceTooLargeError, SourceUnavailableError)

logger = logging.getLogger("uvicorn.error")


@contextmanager
def ingestion_http_errors(action: str):
    """Map project / document / ingestion errors to HTTP errors."""
    try:
        yield
    except HTTPException:
        raise
    except (ProjectNotFoundError, DocumentNotFoundError, CollectionNotFoundError,
            ApiKeyNotFoundError, GroupNotFoundError, EntityNotFoundError) as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except (ProjectExistsError, DocumentBusyError, UnregisteredCollectionError,
            EmbeddingModelMismatchError, ReindexConflictError, IndexNotReadyError,
            RerankerNotConfiguredError, LLMNotConfiguredError, GraphNotEnabledError,
            GraphBuildRunningError, GlinerNotInstalledError) as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except GlinerModelError as e:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(e))
    except (SourceNotAllowedError, AccessDeniedError) as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
    except SourceMissingError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except SourceUnavailableError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except SourceTooLargeError as e:
        raise HTTPException(status_code=status.HTTP_413_CONTENT_TOO_LARGE, detail=str(e))
    except SourceError as e:
        # A web page / S3 request failed: say which and why (no secrets in it).
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(e))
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
    except RerankerError as e:
        logger.error(f"{action}: {e}")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="The reranker failed; see the server logs.",
        )
    except LLMError as e:
        logger.error(f"{action}: {e}")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="The LLM failed; see the server logs.",
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        logger.exception(f"{action}: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"{action} failed.",
        )
