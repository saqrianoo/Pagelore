import logging
import math
import random
import re
import time
from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, List, Optional, Sequence, Tuple

from starlette.concurrency import run_in_threadpool

# Threads that keep the request / job / trace context.
from utils.telemetry import ContextThreadPoolExecutor as ThreadPoolExecutor, llm_purpose

from .BaseController import BaseController
from .LLMController import LLMNotConfiguredError
from .ProjectController import ProjectNotFoundError
from .RetrievalController import RetrievalController, RetrievalOptions, format_citation
from models.access import Viewer
from models.db_schemes import DataChunk
from stores.llm.LLMInterface import LLMError, LLMInterface

# Chunks shorter than this rarely hold something worth asking about.
DEFAULT_MIN_CHARS = 200
EXCERPT_CHARS = 300
# Sampled chunks tried per requested question (the LLM skips some).
MAX_TRIES_PER_QUESTION = 2

QUESTION_SCHEMA = {
    "type": "object",
    "properties": {"question": {"type": "string"}, "answer": {"type": "string"}},
    "required": ["question", "answer"],
}

QUESTION_SYSTEM = """You write test questions for evaluating a search engine \
over a document collection. Each question is answered by a given passage; the \
search engine is then asked it, and should find that passage."""

QUESTION_PROMPT = """Document: {file_name}
<passage>
{text}
</passage>

Write one question that a user of this document collection could realistically \
ask and that this passage answers.
- Use your own words, as a user who has not seen the passage would: do not copy \
its phrases.
- The question must make sense on its own: name the subject instead of saying \
"the passage", "this document" or "the author".
- Write it in the language of the passage.
- If the passage holds nothing a user would search for (a table of contents, \
boilerplate, references, a fragment), set the question to an empty string.
- Also give the answer: the shortest phrase of the passage that answers the \
question (a few words, at most a sentence), copied word for word.{instructions}

Reply as JSON: {{"question": "...", "answer": "..."}}"""


# ------------------------- pure helpers -------------------------

_WORD = re.compile(r"[^\W_]+")


def normalize_text(text: Optional[str]) -> str:
    """The text's words, lowercased: case, spacing, punctuation and Markdown
    (``|``, ``**``, ``#``, ``_``, ...) are ignored, so a quote matches the same
    words however the extractor formatted them."""
    return " ".join(_WORD.findall((text or "").lower()))


def contains_quote(text: str, quote: str) -> bool:
    """Whether normalized ``text`` holds normalized ``quote`` as whole words."""
    return bool(quote) and f" {quote} " in f" {text} "


@dataclass(frozen=True)
class GoldItem:
    """One relevant piece of a question: a chunk, a document, a character
    range of a document's text, or a quote (optionally in one document)."""
    document_id: Optional[int] = None
    char_start: Optional[int] = None
    char_end: Optional[int] = None
    chunk_id: Optional[int] = None
    text: Optional[str] = None  # normalized


@dataclass(frozen=True)
class Retrieved:
    """What a result returned: its document, the chunks it stands for, the
    character ranges it covers and its (normalized) text."""
    document_id: int
    chunk_ids: FrozenSet[int]
    spans: Tuple[Tuple[int, int], ...]
    text: str


def _span(metadata: Optional[dict]) -> Optional[Tuple[int, int]]:
    metadata = metadata or {}
    start, end = metadata.get("char_start"), metadata.get("char_end")
    if isinstance(start, int) and isinstance(end, int) and end > start:
        return start, end
    return None


def retrieved_from_result(result: dict) -> Retrieved:
    """A retrieval result as evaluated: a parent (small-to-big) covers its
    whole range and its matching chunks; neighbors add their text."""
    chunk_ids = {result["chunk_id"]}
    spans = []
    span = _span(result.get("metadata"))
    if span:
        spans.append(span)
    for match in result.get("matches") or ():
        chunk_ids.add(match["chunk_id"])
        span = _span(match.get("metadata"))
        if span and span not in spans:
            spans.append(span)
    return Retrieved(document_id=result["document_id"], chunk_ids=frozenset(chunk_ids),
                     spans=tuple(spans),
                     text=normalize_text(result.get("context") or result.get("text")))


def spans_overlap(a: Tuple[int, int], b: Tuple[int, int], min_overlap: float) -> bool:
    """The ranges share at least ``min_overlap`` of the shorter one."""
    overlap = min(a[1], b[1]) - max(a[0], b[0])
    if overlap <= 0:
        return False
    return overlap >= min_overlap * min(a[1] - a[0], b[1] - b[0])


def covers(gold: GoldItem, item: Retrieved, min_overlap: float) -> bool:
    if gold.chunk_id is not None and gold.chunk_id in item.chunk_ids:
        return True
    if gold.document_id is not None and gold.document_id != item.document_id:
        return False
    if gold.text:
        return contains_quote(item.text, gold.text)
    if gold.char_start is not None:
        return any(spans_overlap((gold.char_start, gold.char_end), span, min_overlap)
                   for span in item.spans)
    # A document alone: any result from it.
    return gold.chunk_id is None and gold.document_id is not None


def score_ranking(golds: Sequence[GoldItem], ranking: Sequence[Retrieved], k: int,
                  min_overlap: float) -> dict:
    """Binary-relevance metrics of one ranking at ``k``. A result is
    relevant when it covers a gold item; each gold item is credited once
    (nDCG gain and recall)."""
    covered = set()
    relevant, gains = [], []
    for item in ranking[:k]:
        hits = {i for i, gold in enumerate(golds) if covers(gold, item, min_overlap)}
        relevant.append(bool(hits))
        gains.append(1.0 if hits - covered else 0.0)
        covered |= hits
    first = next((rank for rank, flag in enumerate(relevant, start=1) if flag), None)
    dcg = sum(gain / math.log2(i + 2) for i, gain in enumerate(gains))
    ideal = min(k, len(golds))
    if golds and len(covered) == len(golds):
        # Fewer results covered every gold item: that many is the ideal.
        ideal = min(ideal, int(sum(gains)))
    idcg = sum(1.0 / math.log2(i + 2) for i in range(ideal))
    return {
        "hit": first is not None,
        "first_relevant_rank": first,
        "reciprocal_rank": 1.0 / first if first else 0.0,
        "ndcg": dcg / idcg if idcg else 0.0,
        "recall": len(covered) / len(golds) if golds else 0.0,
        "precision": sum(relevant) / k,
        "relevant": relevant,
    }


def percentile(values: Sequence[float], pct: float) -> float:
    """Linear-interpolated percentile (``pct`` in 0-100)."""
    if not values:
        return 0.0
    ordered = sorted(values)
    position = (len(ordered) - 1) * pct / 100.0
    low, high = math.floor(position), math.ceil(position)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def interleave_by_document(pairs: Sequence[Tuple[int, int]], seed: Optional[int]) -> List[int]:
    """``(chunk_id, document_id)`` pairs shuffled and taken in turn from each
    document, so a few long documents do not supply every question."""
    rng = random.Random(seed)
    by_document: Dict[int, List[int]] = {}
    for chunk_id, document_id in pairs:
        by_document.setdefault(document_id, []).append(chunk_id)
    queues = list(by_document.values())
    rng.shuffle(queues)
    for queue in queues:
        rng.shuffle(queue)
    order: List[int] = []
    while queues:
        for queue in queues:
            order.append(queue.pop())
        queues = [queue for queue in queues if queue]
    return order


# ------------------------- controller -------------------------

class EvaluationController(BaseController):
    """Measures retrieval quality on a project.

    ``generate_questions`` samples chunks and has the configured LLM write a
    question each one answers (a synthetic test set: the source chunk's
    character range is the relevant answer). ``evaluate`` runs questions
    through ``RetrievalController`` with one or more option sets and reports
    hit rate, MRR, nDCG, recall and precision at ``top_k``, and latency.
    Stateless: the caller keeps the questions and the reports."""

    def __init__(self, retrieval_controller: RetrievalController,
                 llm_client: Optional[LLMInterface] = None):
        super().__init__()
        self.retrieval = retrieval_controller
        self.chunk_model = retrieval_controller.chunk_model
        self.document_model = retrieval_controller.document_model
        self.project_model = retrieval_controller.project_model
        self.llm_client = llm_client
        self.settings = getattr(retrieval_controller.document_model, "app_settings", None)
        self.logger = logging.getLogger("pagelore.evaluation")

    def _project(self, project_id: int):
        project = self.project_model.get_project(project_id)
        if project is None:
            raise ProjectNotFoundError(project_id)
        return project

    def _concurrency(self) -> int:
        return max(1, int(getattr(self.settings, "LLM_CONCURRENCY", 4) or 1))

    # ------------------------- questions -------------------------

    async def generate_questions(self, project_id: int, **kwargs) -> dict:
        return await run_in_threadpool(self.generate_questions_sync, project_id, **kwargs)

    def _question_for(self, chunk: DataChunk, file_name: str,
                      instructions: Optional[str]) -> Tuple[str, Optional[str], int, int]:
        """The question, and the passage's words that answer it (None when
        the LLM did not copy them from the passage)."""
        extra = f"\n- {instructions.strip()}" if instructions and instructions.strip() else ""
        with llm_purpose("evaluation"):
            response = self.llm_client.generate_json(
                QUESTION_PROMPT.format(file_name=file_name, text=chunk.chunk_text,
                                       instructions=extra),
                QUESTION_SCHEMA, system=QUESTION_SYSTEM)
        question = " ".join(str(response.data.get("question") or "").split())
        answer = " ".join(str(response.data.get("answer") or "").split()) or None
        if answer and not contains_quote(normalize_text(chunk.chunk_text),
                                         normalize_text(answer)):
            answer = None
        return question, answer, response.input_tokens or 0, response.output_tokens or 0

    def _try_question_for(self, chunk: DataChunk, file_name: str,
                          instructions: Optional[str]):
        """``_question_for``, or the LLMError when this chunk's reply was
        unusable (a reasoning model that thought until max_tokens, say)."""
        try:
            return self._question_for(chunk, file_name, instructions)
        except LLMError as e:
            self.logger.warning(f"No question for chunk {chunk.chunk_id}: {e}")
            return e

    def generate_questions_sync(self, project_id: int, count: int = 20,
                                document_ids: Optional[List[int]] = None,
                                seed: Optional[int] = None,
                                min_chars: int = DEFAULT_MIN_CHARS,
                                instructions: Optional[str] = None) -> dict:
        if self.llm_client is None:
            raise LLMNotConfiguredError()
        started = time.perf_counter()
        self._project(project_id)
        warnings: List[str] = []
        order = interleave_by_document(
            self.chunk_model.get_sample_chunk_ids(project_id, document_ids, min_chars), seed)
        if not order:
            raise ValueError("The project has no indexed chunks to write questions about"
                             + (f" (with at least {min_chars} characters)." if min_chars else "."))
        if len(order) < count:
            warnings.append(f"Only {len(order)} chunk(s) qualify, so at most that many "
                            "questions were written.")

        questions: List[dict] = []
        skipped = failed = input_tokens = output_tokens = 0
        position, limit = 0, min(len(order), count * MAX_TRIES_PER_QUESTION)
        files: Dict[int, str] = {}
        with ThreadPoolExecutor(max_workers=self._concurrency(),
                                thread_name_prefix="eval-questions") as executor:
            while len(questions) < count and position < limit:
                batch_ids = order[position:min(limit, position + count - len(questions))]
                position += len(batch_ids)
                chunks = self.chunk_model.get_chunks(batch_ids, project_id=project_id)
                missing = {c.document_id for c in chunks} - set(files)
                files.update({d.document_id: d.file_name
                              for d in self.document_model.get_documents(sorted(missing))})
                replies = list(executor.map(
                    lambda c: self._try_question_for(c, files.get(c.document_id, ""),
                                                     instructions),
                    chunks))
                errors = [r for r in replies if isinstance(r, LLMError)]
                if errors and len(errors) == len(replies) and not (questions or skipped
                                                                   or failed):
                    raise errors[0]  # nothing works: misconfigured or unreachable
                for chunk, reply in zip(chunks, replies):
                    if isinstance(reply, LLMError):
                        failed += 1
                        continue
                    question, answer, used_in, used_out = reply
                    input_tokens += used_in
                    output_tokens += used_out
                    if not question:
                        skipped += 1
                        continue
                    questions.append(self._question(len(questions) + 1, question, chunk,
                                                    files.get(chunk.document_id, ""), answer))
        if len(questions) < count and skipped:
            warnings.append(f"The LLM found nothing to ask about in {skipped} chunk(s).")
        if failed:
            warnings.append(f"The LLM failed on {failed} chunk(s), so "
                            + ("other chunks were used instead" if len(questions) == count
                               else "fewer questions were written")
                            + "; see the server logs.")
        return {
            "project_id": project_id,
            "questions": questions,
            "requested": count,
            "skipped": skipped,
            "model": self.llm_client.model_name,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "took_ms": round((time.perf_counter() - started) * 1000, 1),
            "warnings": warnings,
        }

    @staticmethod
    def _question(number: int, question: str, chunk: DataChunk, file_name: str,
                  answer: Optional[str] = None) -> dict:
        span = _span(chunk.chunk_metadata)
        relevant = {"document_id": chunk.document_id, "char_start": span[0],
                    "char_end": span[1]} if span else {"chunk_id": chunk.chunk_id}
        excerpt = chunk.chunk_text[:EXCERPT_CHARS]
        if len(chunk.chunk_text) > EXCERPT_CHARS:
            excerpt = excerpt.rstrip() + "..."
        return {
            "id": f"q{number}",
            "query": question,
            "relevant": [relevant],
            "source": {"chunk_id": chunk.chunk_id, "document_id": chunk.document_id,
                       "chunk_index": chunk.chunk_index, "file_name": file_name,
                       "citation": format_citation(file_name, chunk.chunk_metadata),
                       "excerpt": excerpt, "answer": answer},
        }

    # ------------------------- evaluation -------------------------

    async def evaluate(self, project_id: int, questions: List[dict],
                       configs: List[Tuple[str, Dict[str, Any], RetrievalOptions]],
                       top_k: int, min_overlap: float = 0.5, details: str = "misses",
                       viewers: Optional[Sequence[Optional[Viewer]]] = None) -> dict:
        return await run_in_threadpool(self.evaluate_sync, project_id, questions, configs,
                                       top_k, min_overlap, details, viewers)

    def _gold_items(self, project_id: int, questions: List[dict],
                    warnings: List[str]) -> List[List[GoldItem]]:
        """Each question's relevant items; chunk ids become their document's
        character range, which survives re-chunking the same text."""
        chunk_ids = sorted({item["chunk_id"] for q in questions for item in q["relevant"]
                            if item.get("chunk_id") is not None})
        chunks = {c.chunk_id: c for c in self.chunk_model.get_chunks(chunk_ids,
                                                                     project_id=project_id)}
        missing = [i for i in chunk_ids if i not in chunks]
        if missing:
            warnings.append(f"{len(missing)} relevant chunk id(s) do not exist in this project "
                            f"(deleted or re-processed): {missing[:20]}")
        golds = []
        for question in questions:
            items = []
            for item in question["relevant"]:
                chunk = chunks.get(item.get("chunk_id")) if item.get("chunk_id") else None
                span = _span(chunk.chunk_metadata) if chunk is not None else None
                if chunk is not None:
                    items.append(GoldItem(document_id=chunk.document_id,
                                          char_start=span[0] if span else None,
                                          char_end=span[1] if span else None,
                                          chunk_id=chunk.chunk_id))
                else:
                    items.append(GoldItem(document_id=item.get("document_id"),
                                          char_start=item.get("char_start"),
                                          char_end=item.get("char_end"),
                                          chunk_id=item.get("chunk_id"),
                                          text=normalize_text(item.get("text")) or None))
            golds.append(items)
        return golds

    def evaluate_sync(self, project_id: int, questions: List[dict],
                      configs: List[Tuple[str, Dict[str, Any], RetrievalOptions]],
                      top_k: int, min_overlap: float = 0.5, details: str = "misses",
                      viewers: Optional[Sequence[Optional[Viewer]]] = None) -> dict:
        """``viewers``: per config, the identity it searches as (None: every
        document), in the order of ``configs``."""
        started = time.perf_counter()
        viewers = list(viewers) if viewers is not None else [None] * len(configs)
        if len(viewers) != len(configs):
            raise ValueError("viewers must have one entry per config.")
        self._project(project_id)
        warnings: List[str] = []
        golds = self._gold_items(project_id, questions, warnings)
        uses_vectors = any(options.uses_vectors for _, _, options in configs)
        if any(options.query_transform is not None for _, _, options in configs) and \
                self.retrieval.llm_client is None:
            raise LLMNotConfiguredError()

        runs = [{"scores": [], "latencies": [], "details": [], "warnings": set(),
                 "llm_tokens": {"input": 0, "output": 0}} for _ in configs]
        for number, (question, gold) in enumerate(zip(questions, golds), start=1):
            query = question["query"]
            vector = self.retrieval._query_vector(query, None) if uses_vectors else None
            for (name, _, options), viewer, run in zip(configs, viewers, runs):
                begun = time.perf_counter()
                response = self.retrieval.retrieve_sync(
                    [project_id], query, vector if options.uses_vectors else None, options,
                    viewer=viewer)
                run["latencies"].append((time.perf_counter() - begun) * 1000)
                run["warnings"].update(response.get("warnings") or ())
                transform = response.get("query_transform")
                if transform is not None:
                    run["llm_tokens"]["input"] += transform["input_tokens"]
                    run["llm_tokens"]["output"] += transform["output_tokens"]
                results = response["results"]
                score = score_ranking(gold, [retrieved_from_result(r) for r in results],
                                      top_k, min_overlap)
                run["scores"].append(score)
                if details == "all" or (details == "misses" and not score["hit"]):
                    run["details"].append({
                        "id": question.get("id") or f"q{number}",
                        "query": query,
                        "hit": score["hit"],
                        "first_relevant_rank": score["first_relevant_rank"],
                        "recall": round(score["recall"], 4),
                        "results": [{"rank": r["rank"], "score": r["score"],
                                     "chunk_id": r["chunk_id"], "document_id": r["document_id"],
                                     "file_name": r["file_name"], "citation": r["citation"],
                                     "relevant": flag}
                                    for r, flag in zip(results, score["relevant"])],
                    })

        reports = []
        for (name, raw_options, options), run in zip(configs, runs):
            scores, latencies = run["scores"], run["latencies"]
            count = len(scores) or 1
            report = {
                "name": name,
                "options": raw_options,
                "metrics": {
                    "hit_rate": round(sum(s["hit"] for s in scores) / count, 4),
                    "mrr": round(sum(s["reciprocal_rank"] for s in scores) / count, 4),
                    "ndcg": round(sum(s["ndcg"] for s in scores) / count, 4),
                    "recall": round(sum(s["recall"] for s in scores) / count, 4),
                    "precision": round(sum(s["precision"] for s in scores) / count, 4),
                    "latency_ms_avg": round(sum(latencies) / len(latencies), 1)
                    if latencies else 0.0,
                    "latency_ms_p95": round(percentile(latencies, 95), 1),
                },
                "warnings": sorted(run["warnings"]),
            }
            if options.query_transform is not None:
                report["llm_tokens"] = run["llm_tokens"]
            if details != "none":
                report["details"] = run["details"]
            reports.append(report)

        ranking = sorted(reports, key=lambda r: (-r["metrics"]["ndcg"], -r["metrics"]["mrr"],
                                                 r["metrics"]["latency_ms_avg"]))
        return {
            "project_id": project_id,
            "question_count": len(questions),
            "top_k": top_k,
            "min_overlap": min_overlap,
            "configs": reports,
            "best": ranking[0]["name"] if ranking else None,
            "took_ms": round((time.perf_counter() - started) * 1000, 1),
            "warnings": warnings,
        }
