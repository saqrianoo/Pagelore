import logging
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

from starlette.concurrency import run_in_threadpool

from .BaseController import BaseController
from .DataController import DataController
from .ProjectController import ProjectNotFoundError
from .VectorDBController import VectorDBController
from models import ChunkModel, DocumentModel, ProjectModel, current_job_hold, current_job_id
from models.DocumentModel import is_current
from models.db_schemes import Document, Project
from models.enums import DocumentStatusEnum
from stores.chunking.ChunkerFactory import ChunkerFactory, contextual_text
from stores.chunking.ChunkerInterface import Chunk, ChunkingConfig, DocumentText
from stores.chunking.parents import Parent, assign_parents, build_parents
from stores.chunking.splitting import LengthFunction
from stores.chunking.splitting import ChunkingError
from stores.embeddings.EmbeddingInterface import EmbeddingError
from stores.llm.LLMInterface import LLMError, LLMInterface
from stores.llm.chunk_context import ChunkContextWriter
from stores.loaders.LoaderEnums import ExtractorEnums
from stores.loaders.LoaderFactory import LoaderFactory
from stores.loaders.LoaderInterface import LoadedDocument, Section
from utils import metrics, tracing
from utils.telemetry import llm_purpose, stage


class DocumentNotFoundError(LookupError):
    def __init__(self, document_id: int):
        super().__init__(f"Document {document_id} does not exist in this project.")


class DocumentBusyError(Exception):
    def __init__(self, document_id: int):
        super().__init__(f"Document {document_id} is being processed; retry when it is done "
                         "(or pass force=true if a crash left it stuck).")


class ProcessingError(Exception):
    """Processing failed for a reason the user can act on (the message says why)."""


class JobLostError(Exception):
    """The background job processing the document is no longer this
    worker's: given to another worker (its heartbeat was late), or deleted
    with its project. The worker stops without writing."""

    def __init__(self, job_id: Optional[int]):
        super().__init__(f"Job {job_id} was given to another worker or deleted; this one "
                         "stopped.")


class ReindexConflictError(Exception):
    """Re-indexing would recreate a collection other projects store vectors in."""


class IndexProblemEnums:
    MISSING = "missing"                    # not in the configured vector DB
    MODEL_MISMATCH = "model_mismatch"      # created for another embedding model
    UNREGISTERED = "unregistered"          # no embedding model recorded for it
    EXTERNAL_VECTORS = "external_vectors"  # stores raw vectors, has no model

    # Fixed by recreating the collection (its vectors are dropped).
    RECREATE = (MODEL_MISMATCH, UNREGISTERED, EXTERNAL_VECTORS)


@dataclass
class IndexState:
    """Whether a project's collection fits the configured vector DB and
    embedding model. ``collection_id`` is the record of the usable
    collection; documents indexed with another record are stale."""

    project_id: int
    collection_name: str
    vector_db_backend: str
    configured_embedding: Dict[str, Any]
    collection_exists: bool
    collection_embedding: Optional[Dict[str, Any]] = None
    collection_id: Optional[int] = None
    problem: Optional[str] = None
    message: Optional[str] = None
    documents: Dict[str, int] = field(default_factory=dict)

    @property
    def needs_reindex(self) -> bool:
        return self.problem is not None or self.documents.get("stale", 0) > 0

    def to_dict(self) -> dict:
        return {
            "project_id": self.project_id,
            "collection_name": self.collection_name,
            "vector_db_backend": self.vector_db_backend,
            "configured_embedding": self.configured_embedding,
            "collection_exists": self.collection_exists,
            "collection_embedding": self.collection_embedding,
            "problem": self.problem,
            "message": self.message,
            "documents": self.documents,
            "needs_reindex": self.needs_reindex,
        }


def previous_chunking(document: Document) -> Optional[dict]:
    """The chunking options a document was last indexed with."""
    stored = {k: v for k, v in (document.chunking or {}).items() if k != "resolved_strategy"}
    return stored or None


def is_user_error(error: Exception) -> bool:
    """Its message is recorded on the document as is (``UserErrors``, and
    ValueError: bad options); anything else is logged and summarized."""
    from .UserErrors import USER_ERRORS  # it imports this module
    return isinstance(error, USER_ERRORS + (ValueError,))

# Chunk metadata that is not copied into the vector payload (can be large).
PAYLOAD_SKIPPED_METADATA = ("json_paths",)

# Vectors per vector DB request.
VECTOR_BATCH_SIZE = 100


def length_stats(texts: List[str]) -> dict:
    lengths = [len(text) for text in texts]
    return {"min": min(lengths), "max": max(lengths),
            "avg": round(sum(lengths) / len(lengths), 1)}


def build_chunking_config(settings, project: Optional[Project],
                          options: Optional[dict]) -> ChunkingConfig:
    """Settings defaults, then the project's options, then the request's."""
    merged = {**((project.chunking if project is not None else None) or {}),
              **{k: v for k, v in (options or {}).items() if v is not None}}
    return ChunkingConfig.from_settings(settings, **merged)


def stored_extractor(document: Document) -> str:
    """The extractor that read a document's stored text (native before
    extractors could be chosen)."""
    return (document.document_metadata or {}).get("extractor") or ExtractorEnums.NATIVE.value


def loaded_from_document(document: Document) -> LoadedDocument:
    """The extracted text stored with a document (no need to read the file again)."""
    return LoadedDocument(
        sections=[Section.from_dict(s) for s in document.sections or []],
        loader=document.loader,
        content_type=document.content_type or "text",
        page_unit=document.page_unit,
        metadata=dict(document.document_metadata or {}),
    )


class ProcessController(BaseController):
    """Turns a document into indexed chunks:

    1. load: extract the file's text into sections (each with its page /
       slide / sheet / timestamps); stored on the document, so re-chunking
       never reads the file again;
    2. chunk: split the sections with the chosen strategy (and, with
       ``parent_chunk_size``, group the chunks into parents for small-to-big
       retrieval);
    3. embed: compute each chunk's vector. With ``llm_context``, the
       configured LLM first writes a context for each chunk (contextual
       retrieval), stored and indexed with it;
    4. store: replace the document's chunk (and parent) rows (``chunk_id``
       = vector id);
    5. index: push each chunk's vector to the project's collection with
       ``chunk_id``, ``project_id``, ``document_id``, file name, chunk index
       and its location (pages, headings, rows, times) for citations.

    A failure before step 4 keeps a re-processed document's index (the
    failure is noted); from step 4 on, it removes what was written for the
    document and marks it ``failed`` with the reason. Synchronous internally; the async methods
    run it in the threadpool.
    """

    def __init__(self, project_model: ProjectModel, document_model: DocumentModel,
                       chunk_model: ChunkModel, vectordb_controller: VectorDBController,
                       data_controller: DataController,
                       llm_client: Optional[LLMInterface] = None):
        super().__init__()
        self.llm_client = llm_client
        self.project_model = project_model
        self.document_model = document_model
        self.chunk_model = chunk_model
        self.vectordb_controller = vectordb_controller
        self.data_controller = data_controller
        self.settings = document_model.app_settings
        self.loader_factory = LoaderFactory(self.settings)
        self.chunker_factory = ChunkerFactory(vectordb_controller.embedding_client)
        self.logger = logging.getLogger("pagelore.ingest")

    # ------------------------- lookups -------------------------

    def get_project(self, project_id: int) -> Project:
        project = self.project_model.get_project(project_id)
        if project is None:
            raise ProjectNotFoundError(project_id)
        return project

    def get_document(self, project_id: int, document_id: int) -> Document:
        document = self.document_model.get_document(project_id, document_id)
        if document is None:
            raise DocumentNotFoundError(document_id)
        return document

    def chunking_config(self, project: Optional[Project], options: Optional[dict],
                              preview: bool = False) -> ChunkingConfig:
        """The effective options; ``llm_context`` needs an LLM, except for
        previews (which never call it)."""
        config = build_chunking_config(self.settings, project, options)
        if config.llm_context and self.llm_client is None and not preview:
            raise ChunkingError("llm_context needs an LLM: set LLM_PROVIDER (and LLM_MODEL) "
                                "and restart the app, or turn llm_context off.")
        return config

    # ------------------------- async API -------------------------

    async def process_document(self, project: Project, document: Document,
                                     file_path: Optional[str] = None,
                                     chunking: Optional[dict] = None,
                                     reload: bool = False, force: bool = False) -> Document:
        return await run_in_threadpool(self.process, project, document, file_path, chunking,
                                       reload, force)

    async def preview_document(self, project: Project, document: Document,
                                     chunking: Optional[dict] = None,
                                     limit: int = 20) -> dict:
        return await run_in_threadpool(self.preview_stored, project, document, chunking, limit)

    async def preview_file(self, file_path: str, file_name: str,
                                 chunking: Optional[dict] = None, limit: int = 20) -> dict:
        return await run_in_threadpool(self.preview_file_sync, file_path, file_name,
                                       chunking, limit)

    async def delete_document(self, project: Project, document: Document) -> None:
        await run_in_threadpool(self.delete_document_sync, project, document)

    # ------------------------- processing -------------------------

    def process(self, project: Project, document: Document, file_path: Optional[str] = None,
                      chunking: Optional[dict] = None, reload: bool = False,
                      force: bool = False) -> Document:
        """Load (unless the extracted text is stored and not ``reload``),
        chunk, store and index a document. Raises after recording the failure
        on the document."""
        # Invalid options fail before the document is touched.
        config = self.chunking_config(project, chunking)
        claimed = self.document_model.claim_for_processing(document.document_id, force=force)
        if claimed is None:
            raise DocumentBusyError(document.document_id)
        document, previous_status = claimed

        started = time.monotonic()
        progress = {"written": False, "collection_id": None, "stage": "load", "timings": {}}
        fields = {"document_id": document.document_id, "project_id": project.project_id}
        with tracing.span("ingest.document", {"pagelore.document_id": document.document_id,
                                              "pagelore.project_id": project.project_id,
                                              "pagelore.file_extension":
                                                  document.file_extension}) as current:
            try:
                with self._stage("load", progress):
                    loaded = self._load(document, file_path, reload, config.extractor)
                with self._stage("chunk", progress):
                    chunks, strategy = self._chunk(loaded, config)
                count = self._index(project, document, loaded, chunks, config, progress)
            except JobLostError:
                raise  # the document is another worker's now
            except Exception as error:
                elapsed = time.monotonic() - started
                metrics.INGEST_DOCUMENTS.labels(outcome="failed").inc()
                metrics.INGEST_FAILURES.labels(stage=progress["stage"],
                                               error=type(error).__name__).inc()
                metrics.INGEST_DURATION.observe(elapsed)
                tracing.mark_error(current, error)
                self.logger.warning(
                    f"Document {document.document_id} ('{document.file_name}') failed at the "
                    f"{progress['stage']} stage after {elapsed:.1f}s: "
                    f"{type(error).__name__}: {error}",
                    extra={**fields, "stage": progress["stage"],
                           "error_type": type(error).__name__,
                           "duration_ms": round(elapsed * 1000, 1),
                           "timings_ms": progress["timings"]})
                self._record_failure(project, document, previous_status, progress, error)
                raise
            tracing.set_attributes(current, {"pagelore.chunks": count,
                                             "pagelore.loader": loaded.loader})

        with self._job_write():
            document = self.document_model.update_document(
                document.document_id,
                status=DocumentStatusEnum.INDEXED.value, error=None, chunk_count=count,
                chunking={**config.to_dict(), "resolved_strategy": strategy},
                collection_id=progress["collection_id"],
            )
        elapsed = time.monotonic() - started
        metrics.INGEST_DOCUMENTS.labels(outcome="indexed").inc()
        metrics.INGEST_DURATION.observe(elapsed)
        metrics.INGEST_CHUNKS.observe(count)
        self.logger.info(f"Indexed document {document.document_id} ('{document.file_name}'): "
                         f"{count} {strategy} chunks in {elapsed:.1f}s",
                         extra={**fields, "loader": loaded.loader, "chunks": count,
                                "strategy": strategy, "duration_ms": round(elapsed * 1000, 1),
                                "timings_ms": progress["timings"]})
        self.retire_older_versions(project, document)
        return document

    def retire_older_versions(self, project: Project, document: Document) -> List[int]:
        """Delete the versions an indexed document replaces (same
        external_id, lower version): rows, chunks, vectors and kept files.
        Old versions are not kept; failures are logged, not raised (the new
        version is indexed either way)."""
        deleted = []
        for older in self.document_model.older_versions(document):
            try:
                self.delete_document_sync(project, older)
                deleted.append(older.document_id)
            except Exception as error:
                self.logger.error(f"Could not delete document {older.document_id}, replaced by "
                                  f"version {document.version} (document "
                                  f"{document.document_id}): {error}")
        if deleted:
            self.logger.info(f"Document {document.document_id} ('{document.external_id}' "
                             f"version {document.version}) replaced documents {deleted}")
        return deleted

    def process_quietly(self, project: Project, document: Document,
                              file_path: Optional[str] = None, chunking: Optional[dict] = None,
                              reload: bool = False, force: bool = False) -> Document:
        """``process`` for background tasks and batches: failures are recorded
        on the document (and logged) instead of raised."""
        try:
            return self.process(project, document, file_path, chunking, reload, force)
        except DocumentBusyError as error:
            self.logger.warning(str(error))
        except JobLostError:
            raise  # the job stops: nothing is recorded
        except Exception:
            pass  # recorded on the document by ``process``
        return self.document_model.get_document(project.project_id, document.document_id) \
            or document

    @staticmethod
    @contextmanager
    def _job_write() -> Iterator[None]:
        """Around each write to a document's index or status: in a
        background job, the job stays this worker's until the write is over
        (``JobModel.hold``), or JobLostError is raised before it starts (the
        job was given to another worker, or deleted with its project)."""
        hold = current_job_hold.get()
        if hold is None:
            yield
            return
        with hold() as owned:
            if not owned:
                raise JobLostError(current_job_id.get())
            yield

    def _record_failure(self, project: Project, document: Document,
                              previous_status: Optional[str], progress: dict,
                              error: Exception) -> None:
        """Note why processing failed on the document (``process`` raises
        ``error`` after). A failure to note it is logged, not raised, so
        ``error`` is not hidden; JobLostError is raised."""
        message = self._failure_message(error, document)
        try:
            with self._job_write():
                if previous_status == DocumentStatusEnum.INDEXED.value and \
                        not progress["written"]:
                    # Nothing was replaced yet: keep the working index, note the failure.
                    self.document_model.update_document(
                        document.document_id, status=DocumentStatusEnum.INDEXED.value,
                        error=f"Re-processing failed: {message}")
                else:
                    self._cleanup(project, document)
                    self.document_model.update_document(
                        document.document_id, status=DocumentStatusEnum.FAILED.value,
                        error=message, chunk_count=0, collection_id=None)
        except JobLostError:
            raise
        except Exception as recording:
            self.logger.error(f"Document {document.document_id}: could not record that "
                              f"processing failed ({message}): {recording}")

    def _failure_message(self, error: Exception, document: Document) -> str:
        if isinstance(error, EmbeddingError):
            self.logger.error(f"Document {document.document_id}: embedding failed: {error}")
            return "The embedding provider failed; see the server logs."
        if isinstance(error, LLMError):
            self.logger.error(f"Document {document.document_id}: writing chunk contexts "
                              f"failed: {error}")
            return "The LLM failed while writing the chunk contexts (llm_context); see the " \
                   "server logs."
        if is_user_error(error):
            return str(error)
        self.logger.exception(f"Document {document.document_id}: processing failed: {error}")
        return f"Processing failed ({type(error).__name__}); see the server logs."

    @staticmethod
    @contextmanager
    def _stage(name: str, progress: dict) -> Iterator[None]:
        """An ingestion stage: timed (metrics, trace, ``progress["timings"]``)
        and remembered, so a failure says where it happened."""
        progress["stage"] = name
        with stage(metrics.INGEST_STAGE, name, progress.setdefault("timings", {}),
                   span_prefix="ingest."):
            yield

    def _load(self, document: Document, file_path: Optional[str], reload: bool,
                    extractor: Optional[str] = None) -> LoadedDocument:
        """The document's stored text, unless ``reload`` or it was extracted
        with another extractor than the one that now reads its type (and the
        original file is kept): then the file is extracted again."""
        if document.sections and not reload:
            wanted = self.loader_factory.extractor_for(document.file_name, extractor)
            if stored_extractor(document) == wanted or (
                    wanted == ExtractorEnums.NATIVE.value and
                    not self.loader_factory.has_native_loader(document.file_name)):
                # (A type only Docling reads, with Docling since uninstalled:
                # the text it extracted is still good.)
                return loaded_from_document(document)
            file_path = file_path or self.data_controller.get_document_file_path(document)
            if file_path is None:
                self.logger.warning(
                    f"Document {document.document_id}: extracted with the "
                    f"{stored_extractor(document)} extractor, not {wanted}, but its file was "
                    "not kept; using the stored text.")
                return loaded_from_document(document)

        file_path = file_path or self.data_controller.get_document_file_path(document)
        if file_path is None:
            raise ProcessingError(
                "The original file was not kept (FILE_KEEP_ORIGINALS=false) and its text "
                "was never extracted: upload it again.")
        loaded = self.loader_factory.load(file_path, document.file_name, extractor)
        self.document_model.update_document(
            document.document_id,
            loader=loaded.loader,
            content_type=loaded.content_type,
            page_unit=loaded.page_unit,
            document_metadata=loaded.metadata or None,
            sections=[section.to_dict() for section in loaded.sections],
        )
        return loaded

    def _chunk(self, loaded: LoadedDocument, config: ChunkingConfig) -> Tuple[List[Chunk], str]:
        strategy = self.chunker_factory.resolve_strategy(config, loaded).value
        chunks = self.chunker_factory.chunk(loaded, config)
        if not chunks:
            raise ProcessingError("The document has no text to index.")
        return chunks, strategy

    @staticmethod
    def _parents(loaded: LoadedDocument, chunks: List[Chunk],
                 config: ChunkingConfig) -> List[Parent]:
        """The chunks grouped into parents (small-to-big), if configured."""
        if not config.parent_chunk_size:
            return []
        return build_parents(DocumentText(loaded).text, chunks, config.parent_chunk_size,
                             LengthFunction(config.length_unit, config.token_encoding))

    def _index(self, project: Project, document: Document, loaded: LoadedDocument,
                     chunks: List[Chunk], config: ChunkingConfig, progress: dict) -> int:
        collection_name = project.collection_name
        # Before anything is written: the collection exists and fits the model.
        with self._stage("write", progress):
            entry = self.vectordb_controller._ensure_collection(collection_name)
        progress["collection_id"] = entry.id
        # Also before: the LLM contexts (a failure keeps the previous index).
        if config.llm_context:
            with self._stage("context", progress), llm_purpose("chunk_context"):
                contexts = self._chunk_contexts(document, loaded, chunks)
        else:
            contexts = [None] * len(chunks)
        parents = self._parents(loaded, chunks, config)
        parent_of = assign_parents(parents)
        rows = [{
            "chunk_index": chunk.chunk_index,
            "chunk_text": chunk.text,
            "chunk_metadata": {**chunk.metadata, "char_start": chunk.char_start,
                               "char_end": chunk.char_end},
            "parent_index": parent_of.get(chunk.chunk_index),
            "chunk_context": context,
        } for chunk, context in zip(chunks, contexts)]
        embedding_texts = [chunk.text for chunk in chunks]
        if config.contextual_header:
            embedding_texts = [contextual_text(chunk, document.file_name, loaded.metadata,
                                               context)
                               for chunk, context in zip(chunks, contexts)]
        elif config.llm_context:
            embedding_texts = [f"{context}\n\n{chunk.text}" if context else chunk.text
                               for chunk, context in zip(chunks, contexts)]
        # Also before: the vectors (an embedding failure keeps the previous index).
        with self._stage("embed", progress):
            vectors = self.vectordb_controller.embed_texts(collection_name, embedding_texts)

        # The writes, while the job (if any) stays this worker's. Re-processing
        # drops the previous chunks and vectors first. The document stops
        # counting as indexed into the collection before they go, so a job
        # interrupted from here on does not keep it ``indexed``.
        with self._stage("write", progress), self._job_write():
            progress["written"] = True
            if document.collection_id is not None:
                self.document_model.update_document(document.document_id, collection_id=None)
            self._cleanup(project, document)
            # In the project's language as it is now (read under a lock).
            chunk_ids, parent_ids = self.chunk_model.insert_chunks_with_parents(
                project_id=project.project_id, document_id=document.document_id, chunks=rows,
                parents=[{"parent_index": p.parent_index, "parent_text": p.text,
                          "parent_metadata": p.metadata} for p in parents])
            parent_id_of = {p.parent_index: pid for p, pid in zip(parents, parent_ids)}

            records = []
            for chunk_id, row, chunk in zip(chunk_ids, rows, chunks):
                location = {k: v for k, v in row["chunk_metadata"].items()
                            if k not in PAYLOAD_SKIPPED_METADATA}
                record = {
                    **location,
                    "chunk_id": chunk_id,
                    "project_id": project.project_id,
                    "document_id": document.document_id,
                    "file_name": document.file_name,
                    "chunk_index": row["chunk_index"],
                    "text": chunk.text,
                }
                if row["parent_index"] in parent_id_of:
                    record["parent_id"] = parent_id_of[row["parent_index"]]
                records.append(record)
            inserted = self.vectordb_controller._insert_records(
                collection_name, records, texts=None, vectors=vectors, record_ids=chunk_ids,
                batch_size=VECTOR_BATCH_SIZE,
            )
        if not inserted:
            raise ProcessingError("The vector DB rejected the chunks; see the server logs.")
        return len(chunk_ids)

    def _chunk_contexts(self, document: Document, loaded: LoadedDocument,
                        chunks: List[Chunk]) -> List[str]:
        """The LLM-written context of each chunk; unchanged chunks of a
        re-processed document keep theirs."""
        if self.llm_client is None:
            raise ChunkingError("llm_context needs an LLM: set LLM_PROVIDER.")
        started = time.monotonic()
        writer = ChunkContextWriter(
            self.llm_client,
            concurrency=getattr(self.settings, "LLM_CONCURRENCY", 4),
            max_document_chars=getattr(self.settings, "LLM_CONTEXT_MAX_DOCUMENT_CHARS", 60000))
        result = writer.write(
            DocumentText(loaded).text, document.file_name,
            [(chunk.text, chunk.char_start, chunk.char_end) for chunk in chunks],
            known=self.chunk_model.get_contexts_by_document(document.document_id))
        self.logger.info(f"Document {document.document_id}: {result.generated} chunk contexts "
                         f"written, {result.reused} reused ({result.input_tokens} input / "
                         f"{result.output_tokens} output tokens) in "
                         f"{time.monotonic() - started:.1f}s")
        return result.contexts

    def _cleanup(self, project: Project, document: Document) -> None:
        """Remove a document's vectors and chunk (and parent) rows (best effort
        for vectors)."""
        try:
            if project.collection_name and self.vectordb_controller.vectordb_client \
                    .is_collection_existed(project.collection_name):
                self.vectordb_controller.vectordb_client.delete_by_filter(
                    collection_name=project.collection_name,
                    filters={"document_id": document.document_id})
        except Exception as error:
            self.logger.error(f"Could not delete the vectors of document "
                              f"{document.document_id}: {error}")
        self.chunk_model.delete_chunks_by_document(document.document_id)

    def delete_document_sync(self, project: Project, document: Document) -> None:
        if project.collection_name and self.vectordb_controller.vectordb_client \
                .is_collection_existed(project.collection_name):
            self.vectordb_controller.vectordb_client.delete_by_filter(
                collection_name=project.collection_name,
                filters={"document_id": document.document_id})
        self.document_model.delete_document(document.document_id)
        self.data_controller.delete_document_file(document)

    # ------------------------- index state / re-indexing -------------------------

    def index_state(self, project: Project, with_counts: bool = True) -> IndexState:
        """Compare the project's collection with the configured vector DB and
        embedding model (read only: nothing is created or dropped)."""
        vectordb = self.vectordb_controller
        embedder = vectordb.embedding_client
        name = project.collection_name
        state = IndexState(
            project_id=project.project_id,
            collection_name=name,
            vector_db_backend=vectordb.collection_model.vector_db_backend,
            configured_embedding={"provider": embedder.provider_name,
                                  "model": embedder.model_name,
                                  "size": embedder.get_dimension()},
            collection_exists=bool(vectordb.vectordb_client.is_collection_existed(name)),
        )
        entry = vectordb.collection_model.get_collection(name)
        if entry is not None:
            state.collection_embedding = {"provider": entry.embedding_provider,
                                          "model": entry.embedding_model,
                                          "size": entry.embedding_size}
        configured = (embedder.provider_name, embedder.model_name, embedder.get_dimension())

        if not state.collection_exists:
            state.problem = IndexProblemEnums.MISSING
            state.message = (f"Collection '{name}' does not exist in the configured "
                             f"{state.vector_db_backend} database (the vector DB changed, or "
                             "the collection was deleted). Re-index to create it and push the "
                             "documents into it.")
        elif entry is None:
            state.problem = IndexProblemEnums.UNREGISTERED
            state.message = (f"No embedding model is recorded for collection '{name}'. "
                             "Re-index to recreate it for the configured model.")
        elif entry.external_vectors:
            state.problem = IndexProblemEnums.EXTERNAL_VECTORS
            state.message = (f"Collection '{name}' stores external vectors. Re-index to "
                             "recreate it for the configured embedding model.")
        elif (entry.embedding_provider, entry.embedding_model, entry.embedding_size) != configured:
            state.problem = IndexProblemEnums.MODEL_MISMATCH
            state.message = (f"Collection '{name}' was created for {entry.embedding_provider} "
                             f"model '{entry.embedding_model}' ({entry.embedding_size}-d), but "
                             f"{configured[0]} model '{configured[1]}' ({configured[2]}-d) is "
                             "configured. Re-index to recreate it and re-embed the documents "
                             "(from their stored text).")
        else:
            state.collection_id = entry.id

        if with_counts:
            state.documents = self.document_model.count_index_states(
                project.project_id, state.collection_id)
        return state

    def try_index_state(self, project: Project) -> Optional[IndexState]:
        """``index_state`` without the counts, or None when the vector DB can
        not be reached (listing documents should not fail for it)."""
        try:
            return self.index_state(project, with_counts=False)
        except Exception as error:
            self.logger.warning(f"Index state of project {project.project_id}: {error}")
            return None

    def prepare_reindex(self, project: Project, everything: bool = False,
                              chunking: Optional[dict] = None, force: bool = False,
                              recreate_shared: bool = False) -> dict:
        """Make the project's collection fit the configured vector DB and
        embedding model (create it, or recreate it, which drops its vectors),
        and pick the documents to process: those not indexed into it (stale or
        failed), or with ``everything`` all processed ones. Documents only
        stored (pending) are left alone."""
        if chunking is not None:
            self.chunking_config(project, chunking)  # reject bad options first
        name = project.collection_name
        vectordb = self.vectordb_controller
        state = self.index_state(project, with_counts=False)

        collection = "kept"
        if state.problem in IndexProblemEnums.RECREATE:
            others = self.project_model.count_projects_using_collection(
                name, exclude_project_id=project.project_id)
            if others and not recreate_shared:
                raise ReindexConflictError(
                    f"Collection '{name}' is shared with {others} other project(s); "
                    "recreating it drops their vectors too (their documents then show as "
                    "stale). Pass recreate_shared=true to do it anyway.")
            vectordb._create_collection(name, do_reset=True, embedding_size=None)
            collection = "recreated"
        elif state.problem == IndexProblemEnums.MISSING:
            vectordb._ensure_collection(name)
            collection = "created"
        if collection != "kept":
            self.logger.info(f"Re-index of project {project.project_id}: collection "
                             f"'{name}' {collection} ({state.problem}).")
            state = self.index_state(project, with_counts=False)

        targets, skipped = [], []
        for document in self.document_model.list_all_documents(project.project_id):
            if document.status == DocumentStatusEnum.PENDING.value:
                continue
            if document.status == DocumentStatusEnum.PROCESSING.value and not force:
                skipped.append({"document_id": document.document_id,
                                "file_name": document.file_name,
                                "reason": "Being processed (force=true takes it anyway)."})
                continue
            if everything or not is_current(document, state.collection_id):
                targets.append(document)
        return {"collection": collection, "targets": targets, "skipped": skipped}

    def run_reindex(self, project: Project, documents: List[Document],
                          chunking: Optional[dict] = None, reload: bool = False,
                          force: bool = False,
                          should_stop: Optional[Callable[[], bool]] = None,
                          on_document: Optional[Callable[[Document], None]] = None
                          ) -> List[Document]:
        """Process each document (failures are recorded on it), with
        ``chunking`` or else the options it was last indexed with. Background
        jobs pass ``should_stop`` (checked before each document; the results
        then stop short) and ``on_document`` (called after each)."""
        started = time.monotonic()
        results = []
        for document in documents:
            if should_stop is not None and should_stop():
                break
            options = chunking
            if options is None:
                options = previous_chunking(document)
                try:
                    self.chunking_config(project, options)
                except ChunkingError:
                    options = None  # options this version no longer accepts: the defaults
            results.append(self.process_quietly(project, document, None, options, reload, force))
            if on_document is not None:
                on_document(results[-1])
        indexed = sum(d.status == DocumentStatusEnum.INDEXED.value for d in results)
        self.logger.info(f"Re-indexed project {project.project_id}: {indexed}/{len(results)} "
                         f"documents in {time.monotonic() - started:.1f}s")
        return results

    # ------------------------- previews -------------------------

    def preview_stored(self, project: Project, document: Document,
                             chunking: Optional[dict], limit: int) -> dict:
        """How a document would be chunked with other options (nothing is stored)."""
        if not document.sections:
            raise ProcessingError("The document has not been extracted yet: process it first.")
        return self._preview(loaded_from_document(document),
                             self.chunking_config(project, chunking, preview=True), limit)

    def preview_file_sync(self, file_path: str, file_name: str,
                                chunking: Optional[dict], limit: int) -> dict:
        config = self.chunking_config(None, chunking, preview=True)
        loaded = self.loader_factory.load(file_path, file_name, config.extractor)
        preview = self._preview(loaded, config, limit)
        preview["document"] = {
            "file_name": file_name,
            "loader": loaded.loader,
            "content_type": loaded.content_type,
            "page_unit": loaded.page_unit,
            "metadata": loaded.metadata,
            "section_count": len(loaded.sections),
            "text_length": loaded.text_length,
        }
        return preview

    def _preview(self, loaded: LoadedDocument, config: ChunkingConfig, limit: int) -> dict:
        chunks, strategy = self._chunk(loaded, config)
        parents = self._parents(loaded, chunks, config)
        parent_of = assign_parents(parents)
        preview = {
            "chunking": {**config.to_dict(), "resolved_strategy": strategy},
            "chunk_count": len(chunks),
            "chars": length_stats([chunk.text for chunk in chunks]),
            "chunks": [{
                "chunk_index": chunk.chunk_index,
                "chunk_text": chunk.text,
                "chunk_metadata": {**chunk.metadata, "char_start": chunk.char_start,
                                   "char_end": chunk.char_end},
                "parent_index": parent_of.get(chunk.chunk_index),
            } for chunk in chunks[:limit]],
        }
        if parents:
            preview.update(
                parent_count=len(parents),
                parent_chars=length_stats([parent.text for parent in parents]),
                parents=[{
                    "parent_index": parent.parent_index,
                    "parent_text": parent.text,
                    "parent_metadata": parent.metadata,
                } for parent in parents[:limit]])
        return preview
