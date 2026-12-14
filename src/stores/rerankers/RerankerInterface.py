from abc import ABC, abstractmethod
from typing import Any, Iterable, List, Optional, Sequence, Tuple
import logging
import math
import time

from utils import metrics, tracing
from .RerankerEnums import RerankerProviderEnums

logger = logging.getLogger("pagelore.rerank")


class RerankerError(RuntimeError):
    """The reranker failed (unreachable, rejected the request, returned
    something unusable). Input mistakes raise ValueError instead."""


def scores_from_results(results: Iterable[Any], count: int,
                        index_key: str = "index",
                        score_keys: Sequence[str] = ("relevance_score", "score")) -> List[float]:
    """Scores in input order from ``[{index, relevance_score}, ...]`` (dicts
    or objects), the shape most rerank APIs return, best first."""
    scores: List[Optional[float]] = [None] * count
    for item in results:
        get = item.get if isinstance(item, dict) else (lambda key: getattr(item, key, None))
        index = get(index_key)
        score = next((get(key) for key in score_keys if get(key) is not None), None)
        if not isinstance(index, int) or not 0 <= index < count or score is None:
            raise RerankerError(f"Unexpected rerank result: {item!r}"[:300])
        scores[index] = float(score)
    missing = [i for i, score in enumerate(scores) if score is None]
    if missing:
        raise RerankerError(f"The reranker returned no score for {len(missing)} of "
                            f"{count} documents.")
    return scores  # type: ignore[return-value]


class RerankerInterface(ABC):
    """Common contract every reranker implements.

    A reranker (cross-encoder) reads the query together with each document
    and scores how well the document answers it: slower than comparing
    embeddings, but more accurate, so it reorders a short list of retrieved
    candidates.

    Subclasses implement ``_rerank`` for one batch: a score per document, in
    input order. The base class validates input, batches, wraps failures in
    ``RerankerError`` and sorts. Scores are higher-is-better; their scale
    depends on the model (0-1 relevance for most APIs, logits for some local
    cross-encoders).
    """

    PROVIDER: RerankerProviderEnums
    # Most documents sent in one request.
    MAX_BATCH_SIZE = 100

    def __init__(self, model_name: str, batch_size: Optional[int] = None):
        if not model_name:
            raise ValueError(f"{self.PROVIDER.value} needs a model name (RERANKER_MODEL).")
        if batch_size is not None and batch_size <= 0:
            raise ValueError("RERANKER_BATCH_SIZE must be a positive integer.")
        self.model_name = model_name
        self.batch_size = min(batch_size or self.MAX_BATCH_SIZE, self.MAX_BATCH_SIZE)
        self.logger = logging.getLogger(self.__class__.__name__)

    @property
    def provider_name(self) -> str:
        return self.PROVIDER.value

    # ------------------------- lifecycle -------------------------

    def connect(self):
        """Create the client / load the model. Called once at startup."""

    def disconnect(self):
        """Release the client / model."""

    # ------------------------- provider hook -------------------------

    @abstractmethod
    def _rerank(self, query: str, documents: List[str]) -> Sequence[float]:
        """Score one batch (at most ``batch_size`` documents), in input order."""

    # ------------------------- public API -------------------------

    def score(self, query: str, documents: List[str]) -> List[float]:
        """A relevance score per document, in input order."""
        if not isinstance(query, str) or not query.strip():
            raise ValueError("The query must be a non-empty string.")
        if isinstance(documents, str) or not isinstance(documents, (list, tuple)):
            raise ValueError("documents must be a list of strings.")
        for document in documents:
            if not isinstance(document, str) or not document.strip():
                raise ValueError("Every document must be a non-empty string.")

        scores: List[float] = []
        labels = {"provider": self.provider_name, "model": self.model_name}
        for i in range(0, len(documents), self.batch_size):
            batch = list(documents[i:i + self.batch_size])
            # Input was validated above, so anything raised here (including a
            # ValueError from a client library or a score that is not a
            # number) is a provider failure.
            started = time.perf_counter()
            with tracing.span("rerank", {"pagelore.provider": self.provider_name,
                                         "pagelore.model": self.model_name,
                                         "pagelore.documents": len(batch)}) as current:
                try:
                    result = [float(s) for s in self._rerank(query, batch)]
                except RerankerError as e:
                    self._observe(labels, started, len(batch), e, current)
                    raise
                except Exception as e:
                    self._observe(labels, started, len(batch), e, current)
                    raise RerankerError(
                        f"{self.provider_name} reranking with model '{self.model_name}' "
                        f"failed: {e}") from e
                self._observe(labels, started, len(batch), None, current)
            if len(result) != len(batch):
                raise RerankerError(f"{self.provider_name} returned {len(result)} scores for "
                                    f"{len(batch)} documents.")
            if not all(math.isfinite(s) for s in result):
                raise RerankerError(f"{self.provider_name} returned a score that is not a "
                                    "finite number.")
            scores.extend(result)
        return scores

    @staticmethod
    def _observe(labels: dict, started: float, count: int, error: Optional[BaseException],
                 current) -> None:
        elapsed = time.perf_counter() - started
        metrics.RERANK_REQUESTS.labels(**labels, outcome=metrics.outcome_of(error)).inc()
        metrics.RERANK_DURATION.labels(**labels).observe(elapsed)
        if error is None:
            metrics.RERANK_DOCUMENTS.labels(**labels).inc(count)
        else:
            tracing.mark_error(current, error)
        logger.debug("Reranked %d passage(s) with %s '%s' in %.0fms%s", count,
                     labels["provider"], labels["model"], elapsed * 1000,
                     f": {type(error).__name__}" if error else "",
                     extra={"provider": labels["provider"], "documents": count,
                            "duration_ms": round(elapsed * 1000, 1)})

    def rerank(self, query: str, documents: List[str],
               top_n: Optional[int] = None) -> List[Tuple[int, float]]:
        """``[(index, score)]`` best first: the ``top_n`` (default all)
        documents most relevant to the query. Ties keep the input order."""
        if top_n is not None and top_n <= 0:
            raise ValueError("top_n must be a positive integer.")
        scores = self.score(query, documents)
        ranked = sorted(enumerate(scores), key=lambda item: (-item[1], item[0]))
        return ranked[:top_n] if top_n is not None else ranked

    def info(self) -> dict:
        return {"provider": self.provider_name, "model": self.model_name,
                "batch_size": self.batch_size}
