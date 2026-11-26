import math
from typing import List

from ..ChunkerInterface import Chunk, ChunkerInterface, DocumentText
from ..ChunkingEnums import ChunkingStrategyEnums, SemanticThresholdEnums
from ..splitting import SENTENCE_PATTERN, ChunkingError, compile_separators, percentile, split_at, trim_span

# Most sentences embedded in one chunking call; past this, groups of
# sentences are embedded together to keep the request count bounded.
MAX_SENTENCES = 5000


def _cosine_distance(a: List[float], b: List[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return 1.0 - (dot / norm if norm else 0.0)


def _mean(values):
    return sum(values) / len(values) if values else 0.0


class SemanticChunker(ChunkerInterface):
    """Splits where the meaning changes (Greg Kamradt's method): each
    sentence is embedded with ``semantic_buffer_size`` neighbours on each
    side, and the text is cut where the cosine distance between neighbouring
    sentences passes a threshold (``semantic_threshold_type`` /
    ``semantic_threshold_amount``). Groups longer than ``chunk_size`` are
    split recursively. Embeds every sentence once, with the project's
    embedding model."""

    STRATEGY = ChunkingStrategyEnums.SEMANTIC
    DESCRIPTION = ("Sentences grouped where the meaning shifts (embedding distance; "
                   "percentile / standard_deviation / interquartile / gradient)")
    NEEDS_EMBEDDINGS = True

    def split(self, document: DocumentText) -> List[Chunk]:
        if self.embedding_client is None:
            raise ChunkingError("The semantic strategy needs an embedding model.")
        text = document.text
        # Sentences, and lines (lists, table rows, verse) as sentences too.
        pattern = compile_separators([SENTENCE_PATTERN + r"|\n"], True)[0]
        sentences = [span for a, b in split_at(pattern, text, 0, len(text))
                     for span in [trim_span(text, a, b)] if span]
        sentences = self._bounded(text, sentences)
        if len(sentences) < 3:
            return self.chunks_from_spans(text, self.split_range(text, 0, len(text)))

        buffer = self.config.semantic_buffer_size
        windows = [" ".join(text[a:b] for a, b in sentences[max(i - buffer, 0):i + buffer + 1])
                   for i in range(len(sentences))]
        vectors = self.embedding_client.embed_documents(windows)
        distances = [_cosine_distance(vectors[i], vectors[i + 1]) for i in range(len(vectors) - 1)]
        breaks = self._breakpoints(distances)

        chunks, group_start = [], 0
        for index in sorted(breaks) + [len(sentences) - 1]:
            start, end = sentences[group_start][0], sentences[index][1]
            chunks.extend(self.chunks_from_spans(text, self.split_range(text, start, end)))
            group_start = index + 1
            if group_start >= len(sentences):
                break
        return chunks

    @staticmethod
    def _bounded(text, sentences):
        """Join neighbouring sentences so no more than MAX_SENTENCES are embedded."""
        if len(sentences) <= MAX_SENTENCES:
            return sentences
        per_group = math.ceil(len(sentences) / MAX_SENTENCES)
        return [(sentences[i][0], sentences[min(i + per_group, len(sentences)) - 1][1])
                for i in range(0, len(sentences), per_group)]

    def _breakpoints(self, distances: List[float]) -> List[int]:
        """Indexes ``i`` where the text is cut between sentence i and i + 1."""
        kind = SemanticThresholdEnums(self.config.semantic_threshold_type)
        amount = self.config.semantic_threshold_amount
        values = distances
        if kind == SemanticThresholdEnums.PERCENTILE:
            threshold = percentile(distances, amount)
        elif kind == SemanticThresholdEnums.STANDARD_DEVIATION:
            mean = _mean(distances)
            threshold = mean + amount * math.sqrt(_mean([(d - mean) ** 2 for d in distances]))
        elif kind == SemanticThresholdEnums.INTERQUARTILE:
            threshold = _mean(distances) + amount * (percentile(distances, 75) - percentile(distances, 25))
        else:  # GRADIENT: where the distance changes fastest
            values = _gradient(distances)
            threshold = percentile(values, amount)
        return [i for i, value in enumerate(values) if value > threshold]


def _gradient(values: List[float]) -> List[float]:
    """numpy.gradient for unit spacing."""
    if len(values) < 2:
        return [0.0] * len(values)
    gradient = [values[1] - values[0]]
    gradient += [(values[i + 1] - values[i - 1]) / 2 for i in range(1, len(values) - 1)]
    gradient.append(values[-1] - values[-2])
    return gradient
