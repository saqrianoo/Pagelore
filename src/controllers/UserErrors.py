"""The errors whose message is meant for API users (it says what to fix and
holds no internals or secrets). Routes return them as they are
(``routes/errors.py`` maps each to a 4xx, or 502 for a source), jobs store
them as the job's error, and processing records them on the document.
Anything else (a provider, a bug) is logged and summarized instead."""
from stores.chunking.splitting import ChunkingError
from stores.graph.gliner_extractor import GlinerModelError, GlinerNotInstalledError
from stores.loaders.LoaderInterface import LoaderError
from stores.sources.SourceErrors import SourceError

from .AccessController import AccessDeniedError, GroupNotFoundError
from .AuthController import ApiKeyNotFoundError
from .DataController import FileTooLargeError
from .GraphController import EntityNotFoundError, GraphBuildRunningError, GraphNotEnabledError
from .LLMController import LLMNotConfiguredError
from .ProcessController import (DocumentBusyError, DocumentNotFoundError, ProcessingError,
                                ReindexConflictError)
from .ProjectController import (ProjectExistsError, ProjectNotFoundError,
                                UnknownTextSearchLanguageError)
from .RerankController import RerankerNotConfiguredError
from .RetrievalController import IndexNotReadyError
from .VectorDBController import (CollectionNotFoundError, EmbeddingModelMismatchError,
                                 UnregisteredCollectionError)

USER_ERRORS = (
    ProjectNotFoundError, ProjectExistsError, UnknownTextSearchLanguageError,
    DocumentNotFoundError, DocumentBusyError, ProcessingError, ReindexConflictError,
    CollectionNotFoundError, UnregisteredCollectionError, EmbeddingModelMismatchError,
    IndexNotReadyError, ApiKeyNotFoundError, RerankerNotConfiguredError,
    LLMNotConfiguredError, FileTooLargeError, AccessDeniedError, GroupNotFoundError,
    SourceError, LoaderError, ChunkingError,
    GraphNotEnabledError, GraphBuildRunningError, EntityNotFoundError,
    GlinerNotInstalledError, GlinerModelError,
)
