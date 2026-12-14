from abc import ABC, abstractmethod
from typing import List, Optional, Sequence
import logging
import math
import threading
import time

from utils import metrics, tracing
from .EmbeddingEnums import EmbeddingProviderEnums, InputType

logger = logging.getLogger("pagelore.embedding")


class EmbeddingError(RuntimeError):
    """The embedding provider failed (unreachable, rejected the request,
    returned something unusable). Input mistakes raise ValueError instead."""


class EmbeddingInterface(ABC):
    """Common contract every embedding provider implements.

    Subclasses implement ``_embed`` for one batch of already-prefixed texts.
    The base class handles validation, query/document prefixes, batching,
    optional L2 normalization and dimension checks, so every provider
    behaves the same way:

    - ``embed_documents(texts)`` embeds passages to store.
    - ``embed_query(text)`` / ``embed_queries(texts)`` embed search queries.
    - ``get_dimension()`` is the vector size this model produces. It comes
      from the configured ``dimensions``, else from the model itself, else
      from one probe request, and is cached.
    """

    PROVIDER: EmbeddingProviderEnums
    # Largest number of texts sent in one request.
    MAX_BATCH_SIZE = 96
    # Whether the provider can shorten vectors (Matryoshka / output dimension).
    SUPPORTS_DIMENSIONS = False

    def __init__(self, model_name: str,
                       dimensions: Optional[int] = None,
                       batch_size: Optional[int] = None,
                       query_prefix: str = "",
                       document_prefix: str = "",
                       normalize: bool = True):
        if not model_name:
            raise ValueError(f"{self.PROVIDER.value} needs a model name (EMBEDDING_MODEL).")
        if dimensions is not None:
            if not self.SUPPORTS_DIMENSIONS:
                raise ValueError(
                    f"{self.PROVIDER.value} can not change the vector size; "
                    "leave EMBEDDING_DIMENSIONS empty."
                )
            if dimensions <= 0:
                raise ValueError("EMBEDDING_DIMENSIONS must be a positive integer.")
        if batch_size is not None and batch_size <= 0:
            raise ValueError("EMBEDDING_BATCH_SIZE must be a positive integer.")

        self.model_name = model_name
        self.dimensions = dimensions
        self.batch_size = min(batch_size or self.MAX_BATCH_SIZE, self.MAX_BATCH_SIZE)
        self.query_prefix = query_prefix or ""
        self.document_prefix = document_prefix or ""
        self.normalize = normalize

        self._dimension: Optional[int] = dimensions
        self._dimension_lock = threading.Lock()
        self.logger = logging.getLogger(self.__class__.__name__)

    @property
    def provider_name(self) -> str:
        return self.PROVIDER.value

    # ------------------------- lifecycle -------------------------

    def connect(self):
        """Create the client / load the model. Called once at startup."""

    def disconnect(self):
        """Release the client / model."""

    # ------------------------- provider hooks -------------------------

    @abstractmethod
    def _embed(self, texts: List[str], input_type: InputType) -> Sequence[Sequence[float]]:
        """Embed one batch (at most ``batch_size`` texts), in order."""

    def _model_dimension(self) -> Optional[int]:
        """The model's vector size if it can be known without a request."""
        return None

    # ------------------------- public API -------------------------

    def embed_documents(self, texts: List[str]) -> List[List[float]]:
        return self._embed_all(texts, InputType.DOCUMENT)

    def embed_query(self, text: str) -> List[float]:
        return self.embed_queries([text])[0]

    def embed_queries(self, texts: List[str]) -> List[List[float]]:
        return self._embed_all(texts, InputType.QUERY)

    def get_dimension(self) -> int:
        if self._dimension is None:
            with self._dimension_lock:
                if self._dimension is None:
                    size = self._model_dimension()
                    if size is None:
                        # One probe request; it also sets self._dimension.
                        size = len(self._embed_all(["dimension probe"], InputType.DOCUMENT)[0])
                    self._dimension = int(size)
        return self._dimension

    def info(self) -> dict:
        return {
            "provider": self.provider_name,
            "model": self.model_name,
            "dimension": self.get_dimension(),
        }

    # ------------------------- internals -------------------------

    def _embed_all(self, texts: List[str], input_type: InputType) -> List[List[float]]:
        if isinstance(texts, str) or not isinstance(texts, (list, tuple)):
            raise ValueError("texts must be a list of strings.")
        for text in texts:
            if not isinstance(text, str) or not text.strip():
                raise ValueError("Every text must be a non-empty string.")
        if not texts:
            return []

        prefix = self.query_prefix if input_type == InputType.QUERY else self.document_prefix
        texts = [prefix + text for text in texts]

        vectors: List[List[float]] = []
        labels = {"provider": self.provider_name, "model": self.model_name,
                  "input_type": input_type.value}
        for i in range(0, len(texts), self.batch_size):
            batch = texts[i:i + self.batch_size]
            started = time.perf_counter()
            with tracing.span("embedding", {"pagelore.provider": self.provider_name,
                                            "pagelore.model": self.model_name,
                                            "pagelore.input_type": input_type.value,
                                            "pagelore.texts": len(batch)}) as current:
                try:
                    result = self._embed(batch, input_type)
                except (ValueError, EmbeddingError) as e:
                    self._observe(labels, started, len(batch), e, current)
                    raise
                except Exception as e:
                    self._observe(labels, started, len(batch), e, current)
                    raise EmbeddingError(
                        f"{self.provider_name} embedding with model '{self.model_name}' "
                        f"failed: {e}") from e
                self._observe(labels, started, len(batch), None, current)

            result = [[float(v) for v in vector] for vector in result]
            if len(result) != len(batch):
                raise EmbeddingError(
                    f"{self.provider_name} returned {len(result)} vectors for {len(batch)} texts."
                )
            vectors.extend(result)

        self._check_sizes(vectors)
        if self.normalize:
            vectors = [self._l2_normalize(v) for v in vectors]
        return vectors

    @staticmethod
    def _observe(labels: dict, started: float, count: int, error: Optional[BaseException],
                 current) -> None:
        elapsed = time.perf_counter() - started
        metrics.EMBEDDING_REQUESTS.labels(**labels, outcome=metrics.outcome_of(error)).inc()
        metrics.EMBEDDING_DURATION.labels(**labels).observe(elapsed)
        if error is None:
            metrics.EMBEDDING_TEXTS.labels(**labels).inc(count)
        else:
            tracing.mark_error(current, error)
        logger.debug("Embedded %d %s text(s) with %s '%s' in %.0fms%s", count,
                     labels["input_type"], labels["provider"], labels["model"], elapsed * 1000,
                     f": {type(error).__name__}" if error else "",
                     extra={"provider": labels["provider"], "texts": count,
                            "duration_ms": round(elapsed * 1000, 1)})

    def _check_sizes(self, vectors: List[List[float]]):
        sizes = {len(v) for v in vectors}
        if len(sizes) != 1 or 0 in sizes:
            raise EmbeddingError(f"{self.provider_name} returned vectors of sizes {sorted(sizes)}.")
        size = sizes.pop()
        if self.dimensions and size != self.dimensions:
            # e.g. an OpenAI-compatible server that silently ignores `dimensions`
            raise EmbeddingError(
                f"{self.provider_name} returned {size}-d vectors, but EMBEDDING_DIMENSIONS="
                f"{self.dimensions}; the model or server does not support it."
            )
        if self._dimension is None:
            self._dimension = size
        elif size != self._dimension:
            raise EmbeddingError(
                f"{self.provider_name} returned {size}-d vectors, expected {self._dimension}."
            )

    @staticmethod
    def _l2_normalize(vector: List[float]) -> List[float]:
        norm = math.sqrt(sum(v * v for v in vector))
        return [v / norm for v in vector] if norm > 0 else vector
