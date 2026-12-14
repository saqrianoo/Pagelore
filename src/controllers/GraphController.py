"""The project knowledge graph: building it from the chunks (entities, what
each chunk says about them, relations between them), browsing it, and the
graph ranking retrieval fuses with its search results.

Retrieval follows HippoRAG: the query's entities (names in the query that
are entities of the graph) and the best search results are the seeds of a
Personalized PageRank over the chunk / entity graph; the chunks it ranks
high are the ones closely tied to the seeds, even when they share no words
with the query.

Synchronous: routes call it from the threadpool, workers from their threads.
"""
import logging
import math
import time
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

from .BaseController import BaseController
from .LLMController import LLMNotConfiguredError
from .ProcessController import ProcessController
from models import GraphModel, JobModel
from models.db_schemes import Project
from models.enums import JobKindEnum, JobStatusEnum
from stores.graph.extraction import (Extraction, longest_matches, partial_name_spans,
                                     query_name_spans)
from stores.graph.gliner_extractor import GlinerExtractor
from stores.graph.llm_extractor import ChunkText, LLMExtractor
from stores.graph.ppr import personalized_pagerank
from stores.graph.rules import RulesExtractor
from stores.graph.settings import GraphRetrievalOptions, GraphSettings
from stores.llm.LLMInterface import LLMInterface
from utils import metrics, tracing
from utils.telemetry import llm_purpose

# Chunks extracted (and stored) at a time; progress is reported, and a stop
# request noticed, after each batch.
BUILD_BATCH = 32
# Retrieval: chunks followed from each entity, and the most nodes the
# subgraph grows to (the walk stays fast and bounded).
CHUNKS_PER_ENTITY = 100
MAX_GRAPH_NODES = 5000
# Entities listed per result (the most relevant first).
ENTITIES_PER_RESULT = 5
# An edge between name variants ("Colossus", "Colossus computer"): weaker
# than a mention, as the two may not be the same thing.
VARIANT_WEIGHT = 0.5


class GraphNotEnabledError(Exception):
    def __init__(self, project_id: int):
        super().__init__(
            f"Project {project_id} has no knowledge graph enabled (PATCH "
            f"/api/v1/projects/{project_id} with {{\"graph\": {{\"enabled\": true}}}}).")


class GraphBuildRunningError(Exception):
    def __init__(self, project_id: int, job_id: int):
        self.job_id = job_id
        super().__init__(f"A graph build of project {project_id} is already queued or "
                         f"running (job {job_id}).")


class EntityNotFoundError(LookupError):
    def __init__(self, entity_id: int):
        super().__init__(f"Entity {entity_id} does not exist.")


@dataclass
class GraphRanking:
    """The graph's ranking of chunks for one query (best first)."""

    chunks: List[Tuple[int, float]]
    # The entities each ranked chunk mentions, most relevant first.
    chunk_entities: Dict[int, List[int]]
    entities: Dict[int, dict]
    info: Dict[str, Any] = field(default_factory=dict)


def graph_settings(project: Project) -> GraphSettings:
    return GraphSettings.from_dict(project.graph)


class GraphController(BaseController):

    def __init__(self, graph_model: GraphModel, process_controller: ProcessController,
                       llm_client: Optional[LLMInterface] = None,
                       job_model: Optional[JobModel] = None,
                       gliner_loader: Optional[Callable[[], Any]] = None):
        super().__init__()
        self.graph_model = graph_model
        self.processor = process_controller
        self.llm_client = llm_client
        self.job_model = job_model
        # Returns the GLiNER model; None loads GRAPH_GLINER_MODEL (tests
        # pass a fake one).
        self.gliner_loader = gliner_loader
        self.logger = logging.getLogger("pagelore.graph")

    # ------------------------- building -------------------------

    def _extractor(self, settings: GraphSettings):
        if settings.extractor == "rules":
            return RulesExtractor(settings.max_entities_per_chunk)
        if settings.extractor == "gliner":
            config = self.processor.settings
            return GlinerExtractor(
                settings.entity_types, settings.max_entities_per_chunk,
                model_name=getattr(config, "GRAPH_GLINER_MODEL", "urchade/gliner_multi-v2.1"),
                threshold=getattr(config, "GRAPH_GLINER_THRESHOLD", 0.5),
                device=getattr(config, "GRAPH_GLINER_DEVICE", "cpu"),
                model_loader=self.gliner_loader)
        if self.llm_client is None:
            raise LLMNotConfiguredError()
        return LLMExtractor(self.llm_client, settings.entity_types,
                            settings.max_entities_per_chunk,
                            concurrency=getattr(self.processor.settings, "LLM_CONCURRENCY", 4))

    def check_build(self, project_id: int, check_jobs: bool = True) -> Project:
        """Raise what would stop a build before queueing it: no project, the
        graph not enabled, no LLM for the ``llm`` extractor (no gliner
        package for ``gliner``), and with ``check_jobs`` a build queued or
        running (queueing checks that again, atomically)."""
        project = self.processor.get_project(project_id)
        settings = graph_settings(project)
        if not settings.enabled:
            raise GraphNotEnabledError(project_id)
        self._extractor(settings)
        if check_jobs and self.job_model is not None:
            jobs, _ = self.job_model.list_jobs(project_id, kind=JobKindEnum.GRAPH.value,
                                               page_size=20)
            for job in jobs:
                if job.status in (JobStatusEnum.QUEUED.value, JobStatusEnum.RUNNING.value):
                    raise GraphBuildRunningError(project_id, job.job_id)
        return project

    def build(self, project_id: int, rebuild: bool = False,
              should_stop: Optional[Callable[[], bool]] = None,
              report: Optional[Callable[[Dict[str, Any]], None]] = None,
              cleared: bool = False) -> Dict[str, Any]:
        """Extract the chunks not extracted yet (all of them after
        ``rebuild``, which clears the graph first) and store what was found.
        ``cleared``: a retried rebuild already cleared the graph (its
        progress says so), so it goes on from the chunks still pending
        instead of paying for the extracted ones again.

        A chunk whose extraction failed is left for the next build; when a
        whole batch fails (the LLM is down), its first error is raised.
        ``result["stopped"]`` is True when ``should_stop`` ended it early."""
        project = self.processor.get_project(project_id)
        settings = graph_settings(project)
        if not settings.enabled:
            raise GraphNotEnabledError(project_id)
        extractor = self._extractor(settings)
        if rebuild and not cleared:
            with ProcessController._job_write():
                self.graph_model.clear(project_id)
            if report is not None:
                report({"stage": "cleared", "cleared": True})
        # Stored with every later report too: the progress is replaced.
        marker = {"cleared": True} if rebuild else {}
        result: Dict[str, Any] = {
            "extractor": extractor.name, "rebuild": rebuild,
            "total": self.graph_model.count_pending(project_id),
            "done": 0, "extracted": 0, "failed": 0, "entities": 0, "relations": 0,
            "input_tokens": 0, "output_tokens": 0, "stopped": False,
        }
        after = 0
        while True:
            if should_stop is not None and should_stop():
                result["stopped"] = True
                break
            batch = self.graph_model.pending_chunks(project_id, BUILD_BATCH, after)
            if not batch:
                break
            after = batch[-1][0].chunk_id
            started = time.perf_counter()
            with tracing.span("graph.extract", {"graph.extractor": extractor.name,
                                                "graph.chunks": len(batch)}) as current, \
                    llm_purpose("graph"):
                outcomes = self._extract(extractor, batch)
                extracted = [(chunk, extraction) for chunk, extraction, _ in outcomes
                             if extraction is not None]
                errors = [error for _, _, error in outcomes if error is not None]
                self._observe_batch(extractor.name, started, extracted, errors, current)
            if errors and not extracted:
                raise errors[0]
            for error in errors[:3]:
                self.logger.warning(f"Graph build of project {project_id}: a chunk failed: "
                                    f"{type(error).__name__}: {error}")
            with ProcessController._job_write():
                self.graph_model.save(project_id, extractor.name, extracted)
            result["done"] += len(batch)
            result["extracted"] += len(extracted)
            result["failed"] += len(errors)
            for _, extraction in extracted:
                result["entities"] += len(extraction.entities)
                result["relations"] += len(extraction.relations)
                result["input_tokens"] += extraction.input_tokens
                result["output_tokens"] += extraction.output_tokens
            if report is not None:
                report({"stage": "extracting", **marker, **{k: result[k] for k in (
                    "total", "done", "extracted", "failed", "input_tokens", "output_tokens")}})
        if not result["stopped"]:
            with ProcessController._job_write():
                result["orphans_deleted"] = self.graph_model.delete_orphans(project_id)
        result["pending"] = self.graph_model.count_pending(project_id)
        return result

    def _observe_batch(self, extractor: str, started: float, extracted, errors,
                       current) -> None:
        elapsed = time.perf_counter() - started
        entities = sum(len(extraction.entities) for _, extraction in extracted)
        relations = sum(len(extraction.relations) for _, extraction in extracted)
        metrics.GRAPH_BATCH_DURATION.labels(extractor=extractor).observe(elapsed)
        metrics.GRAPH_CHUNKS.labels(extractor=extractor, outcome="extracted").inc(len(extracted))
        if errors:
            metrics.GRAPH_CHUNKS.labels(extractor=extractor, outcome="failed").inc(len(errors))
        metrics.GRAPH_ITEMS.labels(extractor=extractor, kind="entity").inc(entities)
        metrics.GRAPH_ITEMS.labels(extractor=extractor, kind="relation").inc(relations)
        tracing.set_attributes(current, {"graph.extracted": len(extracted),
                                         "graph.failed": len(errors),
                                         "graph.entities": entities,
                                         "graph.relations": relations})
        if errors and not extracted:
            tracing.mark_error(current, errors[0])
        self.logger.debug(f"Graph batch: {len(extracted)} chunks extracted, {len(errors)} "
                          f"failed in {elapsed:.2f}s",
                          extra={"extractor": extractor, "extracted": len(extracted),
                                 "failed": len(errors), "entities": entities,
                                 "relations": relations,
                                 "duration_ms": round(elapsed * 1000, 1)})

    @staticmethod
    def _extract(extractor, batch) -> List[Tuple[Any, Optional[Extraction],
                                                 Optional[Exception]]]:
        if isinstance(extractor, LLMExtractor):
            chunks = {chunk.chunk_id: chunk for chunk, _ in batch}
            texts = [ChunkText(chunk.chunk_id, chunk.chunk_text, file_name or "",
                               chunk.chunk_context) for chunk, file_name in batch]
            return [(chunks[text.chunk_id], extraction, error)
                    for text, extraction, error in extractor.extract_many(texts)]
        if isinstance(extractor, GlinerExtractor):
            outcomes = extractor.extract_many([chunk.chunk_text for chunk, _ in batch])
            return [(chunk, extraction, error)
                    for (chunk, _), (extraction, error) in zip(batch, outcomes)]
        outcomes = []
        for chunk, _ in batch:
            try:
                outcomes.append((chunk, extractor.extract(chunk.chunk_text), None))
            except Exception as error:  # reported like an LLM failure
                outcomes.append((chunk, None, error))
        return outcomes

    def clear(self, project_id: int) -> None:
        self.processor.get_project(project_id)
        self.graph_model.clear(project_id)

    def status(self, project_id: int,
               principals: Optional[Sequence[str]] = None) -> Dict[str, Any]:
        """The settings, the graph's size and the chunks not extracted yet:
        over the whole project, or over the documents ``principals`` may
        see."""
        project = self.processor.get_project(project_id)
        counts = self.graph_model.counts(project_id, principals)
        return {"project_id": project_id, "settings": graph_settings(project).to_dict(),
                **counts,
                "pending_chunks": self.graph_model.count_pending(project_id, principals)}

    # ------------------------- browsing -------------------------

    def list_entities(self, project_id: int, principals: Optional[Sequence[str]], **kwargs
                      ) -> Tuple[List[dict], int]:
        self.processor.get_project(project_id)
        return self.graph_model.list_entities(project_id, principals, **kwargs)

    def get_entity(self, project_id: int, entity_id: int,
                   principals: Optional[Sequence[str]], limit: int = 50) -> dict:
        self.processor.get_project(project_id)
        entity = self.graph_model.get_entity(project_id, entity_id, principals, limit)
        if entity is None:
            raise EntityNotFoundError(entity_id)
        return entity

    def list_relations(self, project_id: int, principals: Optional[Sequence[str]], **kwargs
                       ) -> Tuple[List[dict], int]:
        self.processor.get_project(project_id)
        return self.graph_model.list_relations(project_id, principals, **kwargs)

    def subgraph(self, project_id: int, entity_id: int, principals: Optional[Sequence[str]],
                 hops: int = 1, limit: int = 50) -> dict:
        """The entity and those related to it (up to ``hops`` relations
        away, at most ``limit`` in all), with the relations among them."""
        center = self.get_entity(project_id, entity_id, principals, limit=1)
        nodes: Dict[int, dict] = {entity_id: {"entity_id": entity_id, "name": center["name"],
                                              "type": center["type"], "hop": 0}}
        frontier = [entity_id]
        for hop in range(1, hops + 1):
            found = []
            for current in frontier:
                for related in self.graph_model.related_entities(current, principals, limit):
                    if len(nodes) >= limit:
                        break
                    if related["entity_id"] not in nodes:
                        nodes[related["entity_id"]] = {
                            "entity_id": related["entity_id"], "name": related["name"],
                            "type": related["type"], "hop": hop}
                        found.append(related["entity_id"])
            frontier = found
            if not frontier or len(nodes) >= limit:
                break
        edges = [{"source": s, "target": t, "weight": w}
                 for s, t, w in self.graph_model.relations_among(list(nodes), principals)]
        return {"entity_id": entity_id, "nodes": list(nodes.values()), "edges": edges}

    # ------------------------- retrieval -------------------------

    def rank(self, project_ids: Sequence[int], query: Optional[str],
             seed_chunk_ids: Sequence[int], options: GraphRetrievalOptions,
             principals: Optional[Sequence[str]], document_ids: Optional[Set[int]],
             length: int, warnings: List[str]) -> Optional[GraphRanking]:
        """The chunks ranked by a Personalized PageRank seeded with the
        query's entities and ``seed_chunk_ids`` (the search's best, best
        first), over the visible part of the graph (the documents in
        ``document_ids`` when given). None, with a warning, when there is
        nothing to walk."""
        started = time.perf_counter()
        graph_projects = self.graph_model.projects_with_graph(project_ids)
        missing = [p for p in project_ids if p not in graph_projects]
        if missing:
            warnings.append(
                "No knowledge graph is built for project(s) " +
                ", ".join(str(p) for p in missing) +
                " (POST /api/v1/projects/{id}/graph/build); the graph ranking skips them.")
        if not graph_projects:
            return None
        docs = sorted(document_ids) if document_ids is not None else None

        # Seed entities: the longest query word runs that name an entity,
        # then, in the rest of the query, names that are part of a longer
        # entity name ("VERA-2" of "VERA-2 trial").
        seed_entities: List[dict] = []
        if options.entity_seeds and query:
            spans = query_name_spans(query)
            matches = self.graph_model.match_entities(graph_projects, list(spans))
            kept = set(longest_matches(spans, {m["key"] for m in matches}))
            seed_entities = [m for m in matches if m["key"] in kept]
            partial = partial_name_spans(query, spans, kept)
            if partial:
                found = self.graph_model.match_partial(graph_projects, list(partial))
                kept_partial = set(longest_matches(partial, {m["key"] for m in found}))
                known = {e["entity_id"] for e in seed_entities}
                for match in found:
                    if match["key"] in kept_partial and match["entity_id"] not in known:
                        known.add(match["entity_id"])
                        seed_entities.append(match)
        seed_chunks = list(dict.fromkeys(seed_chunk_ids))[:options.seed_chunks]

        entity_chunks: Dict[int, Set[int]] = defaultdict(set)   # mention edges
        chunk_entities: Dict[int, Set[int]] = defaultdict(set)
        mention_totals: Dict[int, int] = {}
        chunks: Set[int] = set(seed_chunks)
        entities: Set[int] = set()

        def add_mention(entity_id: int, chunk_id: int) -> None:
            entity_chunks[entity_id].add(chunk_id)
            chunk_entities[chunk_id].add(entity_id)
            entities.add(entity_id)
            chunks.add(chunk_id)

        for entity_id, chunk_id in self.graph_model.mentions_of_chunks(seed_chunks):
            add_mention(entity_id, chunk_id)
        frontier = set(entities) | {e["entity_id"] for e in seed_entities}
        visited: Set[int] = set()
        # Name variants are linked without spending a hop: "Colossus" in
        # one chunk and "Colossus computer" in another are one step apart.
        variant_edges: Set[Tuple[int, int]] = set()
        varied: Set[int] = set()
        for hop in range(options.hops):
            for entity_id, variant in self.graph_model.name_variants(sorted(frontier - varied)):
                variant_edges.add((min(entity_id, variant), max(entity_id, variant)))
                if variant not in visited:
                    frontier.add(variant)
            varied |= frontier
            rows = self.graph_model.mentions_of_entities(
                sorted(frontier - visited), principals, docs, CHUNKS_PER_ENTITY)
            visited |= frontier
            new_chunks = set()
            for entity_id, chunk_id, _, total in rows:
                mention_totals[entity_id] = total
                if chunk_id not in chunks:
                    new_chunks.add(chunk_id)
                add_mention(entity_id, chunk_id)
            if hop == options.hops - 1 or len(entities) + len(chunks) >= MAX_GRAPH_NODES \
                    or not new_chunks:
                break
            frontier = set()
            for entity_id, chunk_id in self.graph_model.mentions_of_chunks(sorted(new_chunks)):
                add_mention(entity_id, chunk_id)
                if entity_id not in visited:
                    frontier.add(entity_id)
            if not frontier:
                break

        # A seed entity counts when the caller sees a chunk naming it.
        seed_entities = [e for e in seed_entities if e["entity_id"] in mention_totals]
        if not seed_entities and not seed_chunks:
            warnings.append("The graph ranking found no seed: the query names no entity of "
                            "the graph" + (" and the search returned no chunks."
                                           if options.seed_chunks else
                                           " (and seed_chunks is 0)."))
            return None

        entity_list = sorted(entities)
        chunk_list = sorted(chunks)
        index = {("e", e): i for i, e in enumerate(entity_list)}
        index.update({("c", c): len(entity_list) + i for i, c in enumerate(chunk_list)})
        sources, targets, weights = [], [], []
        for entity_id, linked in entity_chunks.items():
            for chunk_id in linked:
                sources.append(index[("e", entity_id)])
                targets.append(index[("c", chunk_id)])
                weights.append(1.0)
        relation_count = 0
        for source, target, weight in self.graph_model.relations_among(entity_list, principals,
                                                                       docs):
            if source != target:
                sources.append(index[("e", source)])
                targets.append(index[("e", target)])
                weights.append(1.0 + math.log(max(weight, 1.0)))
                relation_count += 1
        for a, b in sorted(variant_edges):
            if a in entities and b in entities:
                sources.append(index[("e", a)])
                targets.append(index[("e", b)])
                weights.append(VARIANT_WEIGHT)

        personalization = [0.0] * len(index)
        entity_mass = 0.5 if seed_chunks else 1.0
        chunk_mass = 1.0 - entity_mass if seed_entities else 1.0
        if seed_entities:
            specificity = {e["entity_id"]: 1.0 / max(1, mention_totals[e["entity_id"]])
                           for e in seed_entities}
            total = sum(specificity.values())
            for entity_id, value in specificity.items():
                personalization[index[("e", entity_id)]] += entity_mass * value / total
        if seed_chunks:
            reciprocal = {c: 1.0 / rank for rank, c in enumerate(seed_chunks, start=1)}
            total = sum(reciprocal.values())
            for chunk_id, value in reciprocal.items():
                personalization[index[("c", chunk_id)]] += chunk_mass * value / total

        scores = personalized_pagerank(len(index), sources, targets, weights, personalization,
                                       damping=options.damping)
        offset = len(entity_list)
        ranked = sorted(((chunk_id, float(scores[offset + i]))
                         for i, chunk_id in enumerate(chunk_list) if scores[offset + i] > 0),
                        key=lambda item: (-item[1], item[0]))[:length]
        entity_score = {e: float(scores[i]) for i, e in enumerate(entity_list)}
        top_entities = {
            chunk_id: sorted(chunk_entities.get(chunk_id, ()),
                             key=lambda e: (-entity_score[e], e))[:ENTITIES_PER_RESULT]
            for chunk_id, _ in ranked}
        shown = {e for linked in top_entities.values() for e in linked} | \
            {e["entity_id"] for e in seed_entities}
        info = {
            "seed_entities": [{"entity_id": e["entity_id"], "name": e["name"],
                               "type": e["type"]} for e in seed_entities],
            "seed_chunks": seed_chunks,
            "entities": len(entity_list), "chunks": len(chunk_list),
            "edges": len(sources), "relations": relation_count,
            "took_ms": round((time.perf_counter() - started) * 1000, 1),
        }
        return GraphRanking(ranked, top_entities, self.graph_model.entity_info(shown), info)
