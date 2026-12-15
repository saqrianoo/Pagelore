"""Contextual retrieval: the LLM writes a short context situating each chunk
in its document ("This section of ACME's 2024 annual report covers Q3
revenue..."). The context is embedded and keyword-indexed with the chunk, so
a chunk that never names its subject can still be found by it."""
from concurrent.futures import FIRST_EXCEPTION, wait
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple
import logging

# Threads that keep the request / job / trace context.
from utils.telemetry import ContextThreadPoolExecutor as ThreadPoolExecutor
from .LLMInterface import LLMInterface

# The start of a long document is sent with the part around each chunk (it
# usually says what the document is).
HEAD_CHARS = 2000
OMITTED = "\n\n[...]\n\n"
MAX_CONTEXT_CHARS = 1000

SYSTEM_PROMPT = """<document name="{file_name}">
{document}
</document>

You situate chunks of the document above within the whole document, to \
improve search retrieval of each chunk.{excerpt_note}"""

EXCERPT_NOTE = " The document is long: only its start and the part around the chunk are " \
               "shown, and [...] marks the omitted text."

USER_PROMPT = """Here is the chunk we want to situate within the whole document:
<chunk>
{chunk}
</chunk>

Give a short, succinct context (one to three sentences) to situate this chunk \
within the overall document for the purposes of improving search retrieval of \
the chunk: say what the document is and what this part of it is about, naming \
the subjects, entities and dates the chunk leaves implicit. Write it in the \
language of the document. Answer only with the succinct context and nothing \
else."""


def document_excerpt(text: str, start: int, end: int, max_chars: int) -> str:
    """The document text sent with the chunk at ``text[start:end]``: all of
    it when it fits in ``max_chars``, else its start and a window around the
    chunk. Windows sit at fixed offsets, so neighboring chunks get the same
    excerpt and the provider's prompt cache can reuse it."""
    if len(text) <= max_chars:
        return text
    head = min(HEAD_CHARS, max_chars // 10)
    size = max_chars - head - 2 * len(OMITTED)
    step = max(1, size // 2)
    center = (start + end) // 2
    window = max(0, center // step - 1) * step
    if not window <= start or end > window + size:
        # A chunk across the window's end: a window around it alone.
        window = max(0, center - size // 2)
    window = max(0, min(window, len(text) - size))
    if window <= head:
        excerpt = text[:window + size]
    else:
        excerpt = text[:head] + OMITTED + text[window:window + size]
    if window + size < len(text):
        excerpt += OMITTED.rstrip()
    return excerpt


def clean_context(text: str, max_chars: int = MAX_CONTEXT_CHARS) -> str:
    """The reply on one line, cut at a word boundary within ``max_chars``."""
    text = " ".join((text or "").split())
    if text.lower().startswith("context:"):
        text = text[len("context:"):].strip()
    if len(text) > max_chars:
        cut = text.rfind(" ", 0, max_chars)
        text = text[:cut if cut > max_chars // 2 else max_chars].rstrip(" ,;:") + "..."
    return text


@dataclass
class ContextResult:
    contexts: List[str]
    generated: int = 0
    reused: int = 0
    input_tokens: int = 0
    output_tokens: int = 0


class ChunkContextWriter:
    """Writes the contexts of one document's chunks with the configured LLM,
    ``concurrency`` requests at a time. The first failure cancels the rest
    and raises (``LLMError``): a document is never indexed with some
    contexts missing."""

    def __init__(self, llm: LLMInterface, concurrency: int = 4,
                 max_document_chars: int = 60000):
        self.llm = llm
        self.concurrency = max(1, int(concurrency or 1))
        self.max_document_chars = max(5000, int(max_document_chars or 60000))
        self.logger = logging.getLogger("pagelore.chunk_context")

    def _write_one(self, document_text: str, file_name: str, chunk_text: str,
                   start: int, end: int) -> Tuple[str, int, int]:
        excerpt = document_excerpt(document_text, start, end, self.max_document_chars)
        system = SYSTEM_PROMPT.format(
            file_name=file_name.replace('"', "'"), document=excerpt,
            excerpt_note=EXCERPT_NOTE if len(excerpt) < len(document_text) else "")
        response = self.llm.generate(USER_PROMPT.format(chunk=chunk_text), system=system,
                                     cache_system=True)
        return (clean_context(response.text), response.input_tokens or 0,
                response.output_tokens or 0)

    def write(self, document_text: str, file_name: str,
              chunks: Sequence[Tuple[str, Optional[int], Optional[int]]],
              known: Optional[Dict[str, str]] = None) -> ContextResult:
        """The context of each ``(text, char_start, char_end)`` chunk, in
        order. ``known`` maps chunk texts to contexts already written (a
        re-processed document's unchanged chunks); identical chunks share
        one request."""
        known = known or {}
        contexts: Dict[str, str] = {}
        todo: Dict[str, Tuple[int, int]] = {}
        reused = 0
        for text, start, end in chunks:
            if text in known and known[text]:
                contexts[text] = known[text]
                reused += 1
            elif text not in todo:
                start = start if start is not None else 0
                todo[text] = (start, end if end is not None else start + len(text))
        result = ContextResult(contexts=[], reused=reused)
        if todo:
            # In document order, so requests sharing an excerpt run together.
            ordered = sorted(todo.items(), key=lambda item: item[1])
            with ThreadPoolExecutor(max_workers=min(self.concurrency, len(ordered)),
                                    thread_name_prefix="chunk-context") as executor:
                futures = {executor.submit(self._write_one, document_text, file_name, text,
                                           start, end): text
                           for text, (start, end) in ordered}
                done, pending = wait(futures, return_when=FIRST_EXCEPTION)
                for future in pending:
                    future.cancel()
                for future in done:
                    error = future.exception()
                    if error is not None:
                        executor.shutdown(wait=True, cancel_futures=True)
                        raise error
                for future, text in futures.items():
                    context, input_tokens, output_tokens = future.result()
                    contexts[text] = context
                    result.input_tokens += input_tokens
                    result.output_tokens += output_tokens
            result.generated = len(ordered)
        result.contexts = [contexts[text] for text, _, _ in chunks]
        return result
