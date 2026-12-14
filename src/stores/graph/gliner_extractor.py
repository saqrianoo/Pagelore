"""The ``gliner`` extractor: a local named entity model (GLiNER, the
``gliner`` extra) finds the entities of the project's ``entity_types`` in
each chunk, in any language the model knows; two entities in the same
sentence are related (co-occurrence, unlabelled, like ``rules``).

No LLM calls, so no cost per chunk, but a model to run: the default
multilingual one is ~1 GB, downloaded from Hugging Face on first use, and
it is slow on a CPU compared with ``rules``. It types the entities, but
writes no descriptions and no relation labels: the ``llm`` extractor reads
the text for those."""
import importlib.util
import logging
import threading
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from .extraction import Extraction, ExtractionBuilder, pairs, sentences

# GLiNER reads up to ~384 tokens: longer text is cut. Chunks are read in
# windows of whole sentences of at most this many words (a longer sentence
# is cut into pieces).
WINDOW_WORDS = 200
# Windows the model reads at a time.
INFERENCE_BATCH = 8
# Entities related within one sentence (pairs grow as the square).
MAX_PAIRED_PER_SENTENCE = 8

logger = logging.getLogger("pagelore.graph")


class GlinerNotInstalledError(Exception):
    def __init__(self):
        super().__init__("The gliner graph extractor needs the gliner extra "
                         "(uv sync --extra gliner, or PAGELORE_EXTRAS=gliner in Docker).")


class GlinerModelError(Exception):
    """The model could not be loaded or run (the details are logged)."""

    def __init__(self, model_name: str, error: Exception):
        super().__init__(f"The GLiNER model '{model_name}' failed ({type(error).__name__}); "
                         "see the server logs.")


def gliner_installed() -> bool:
    return importlib.util.find_spec("gliner") is not None


# Loaded models, shared by the builds of this process: {(name, device): model}.
_models: Dict[Tuple[str, str], Any] = {}
_models_lock = threading.Lock()


def load_model(name: str, device: str) -> Any:
    """The GLiNER model (loaded once per process; the first call downloads
    it unless ``name`` is a local folder or it is cached)."""
    key = (name, device)
    with _models_lock:
        model = _models.get(key)
        if model is None:
            from gliner import GLiNER
            logger.info(f"Loading the GLiNER model {name} on {device}")
            model = GLiNER.from_pretrained(name, map_location=device)
            _models[key] = model
        return model


@dataclass
class _Window:
    """Sentences of one chunk read together: ``spans`` are each sentence's
    (start, end) in ``text``."""

    chunk: int
    text: str
    spans: List[Tuple[int, int]]


def _pieces(text: str) -> List[str]:
    """The text's sentences, those longer than ``WINDOW_WORDS`` words cut."""
    pieces = []
    for sentence in sentences(text):
        words = sentence.split()
        for start in range(0, len(words), WINDOW_WORDS):
            pieces.append(" ".join(words[start:start + WINDOW_WORDS]))
    return pieces


def windows(chunk: int, text: str) -> List[_Window]:
    """The chunk's sentences grouped into windows of at most
    ``WINDOW_WORDS`` words."""
    found: List[_Window] = []
    parts: List[str] = []
    count = 0

    def close():
        spans, offset = [], 0
        for part in parts:
            spans.append((offset, offset + len(part)))
            offset += len(part) + 1
        found.append(_Window(chunk, " ".join(parts), spans))

    for piece in _pieces(text):
        size = len(piece.split())
        if parts and count + size > WINDOW_WORDS:
            close()
            parts, count = [], 0
        parts.append(piece)
        count += size
    if parts:
        close()
    return found


class GlinerExtractor:
    name = "gliner"

    def __init__(self, entity_types: Sequence[str], max_entities: int = 20,
                 model_name: str = "urchade/gliner_multi-v2.1", threshold: float = 0.5,
                 device: str = "cpu", model_loader: Optional[Callable[[], Any]] = None):
        """``model_loader`` returns the model (tests pass a fake one);
        GlinerNotInstalledError without it when the extra is missing."""
        if model_loader is None:
            if not gliner_installed():
                raise GlinerNotInstalledError()
            model_loader = lambda: load_model(model_name, device)  # noqa: E731
        self.model_loader = model_loader
        self.model_name = model_name
        self.threshold = threshold
        self.max_entities = max_entities
        # The model reads labels in words: legal_case -> "legal case".
        self.labels = {t.replace("_", " "): t for t in entity_types}

    def extract(self, text: str) -> Extraction:
        extraction, error = self.extract_many([text])[0]
        if error is not None:
            raise error
        return extraction

    def extract_many(self, texts: Sequence[str]
                     ) -> List[Tuple[Optional[Extraction], Optional[Exception]]]:
        """An extraction, or the error, per text. The model reads every
        window of the batch in one call, so a model failure fails all."""
        all_windows = [w for i, text in enumerate(texts) for w in windows(i, text)]
        predictions: List[List[Dict[str, Any]]] = []
        if all_windows:
            try:
                model = self.model_loader()
                predictions = model.inference([w.text for w in all_windows],
                                              list(self.labels), threshold=self.threshold,
                                              batch_size=INFERENCE_BATCH)
            except Exception as error:
                logger.error(f"GLiNER model {self.model_name}: {type(error).__name__}: {error}")
                failed = GlinerModelError(self.model_name, error)
                return [(None, failed) for _ in texts]
        builders = [ExtractionBuilder(self.max_entities) for _ in texts]
        for window, found in zip(all_windows, predictions):
            builder = builders[window.chunk]
            by_sentence: Dict[int, List[str]] = {}
            for entity in sorted(found or [], key=lambda e: e.get("start", 0)):
                key = builder.entity(str(entity.get("text") or ""),
                                     self.labels.get(entity.get("label")))
                if key is None:
                    continue
                start = entity.get("start", 0)
                sentence = next((i for i, (a, b) in enumerate(window.spans) if a <= start < b),
                                len(window.spans) - 1)
                by_sentence.setdefault(sentence, []).append(key)
            for keys in by_sentence.values():
                for source, target in pairs(keys, MAX_PAIRED_PER_SENTENCE):
                    builder.relation(source, target)
        return [(builder.build(), None) for builder in builders]
