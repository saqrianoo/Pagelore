import logging
import time
from typing import List, Optional, Tuple

from starlette.concurrency import run_in_threadpool

from .BaseController import BaseController
from .DataController import DataController
from .ProjectController import ProjectNotFoundError
from .VectorDBController import (EmbeddingModelMismatchError, UnregisteredCollectionError,
                                 VectorDBController)
from models import ChunkModel, DocumentModel, ProjectModel
from models.db_schemes import Document, Project
from models.enums import DocumentStatusEnum
from stores.chunking.ChunkerFactory import ChunkerFactory, contextual_text
from stores.chunking.ChunkerInterface import Chunk, ChunkingConfig
from stores.chunking.splitting import ChunkingError
from stores.embeddings.EmbeddingInterface import EmbeddingError
from stores.loaders.LoaderFactory import LoaderFactory
from stores.loaders.LoaderInterface import LoadedDocument, LoaderError, Section


class DocumentNotFoundError(LookupError):
    def __init__(self, document_id: int):
        super().__init__(f"Document {document_id} does not exist in this project.")


class DocumentBusyError(Exception):
    def __init__(self, document_id: int):
        super().__init__(f"Document {document_id} is being processed; retry when it is done "
                         "(or pass force=true if a crash left it stuck).")


class ProcessingError(Exception):
    """Processing failed for a reason the user can act on (the message says why)."""


# Errors whose message is shown to the user as is; anything else is logged.
USER_ERRORS = (LoaderError, ChunkingError, ProcessingError, ValueError,
               EmbeddingModelMismatchError, UnregisteredCollectionError)

# Chunk metadata that is not copied into the vector payload (can be large).
PAYLOAD_SKIPPED_METADATA = ("json_paths",)

# Vectors per vector DB request.
VECTOR_BATCH_SIZE = 100


def build_chunking_config(settings, project: Optional[Project],
                          options: Optional[dict]) -> ChunkingConfig:
    """Settings defaults, then the project's options, then the request's."""
    merged = {**((project.chunking if project is not None else None) or {}),
              **{k: v for k, v in (options or {}).items() if v is not None}}
    return ChunkingConfig.from_settings(settings, **merged)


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
    2. chunk: split the sections with the chosen strategy;
    3. store: replace the document's chunk rows (``chunk_id`` = vector id);
    4. embed + index: push each chunk's vector to the project's collection
       with ``chunk_id``, ``project_id``, ``document_id``, file name, chunk
       index and its location (pages, headings, rows, times) for citations.

    A failure removes what was written for the document and marks it
    ``failed`` with the reason. Synchronous internally; the async methods
    run it in the threadpool.
    """

    def __init__(self, project_model: ProjectModel, document_model: DocumentModel,
                       chunk_model: ChunkModel, vectordb_controller: VectorDBController,
                       data_controller: DataController):
        super().__init__()
        self.project_model = project_model
        self.document_model = document_model
        self.chunk_model = chunk_model
        self.vectordb_controller = vectordb_controller
        self.data_controller = data_controller
        self.settings = document_model.app_settings
        self.loader_factory = LoaderFactory(self.settings)
        self.chunker_factory = ChunkerFactory(vectordb_controller.embedding_client)
        self.logger = logging.getLogger("uvicorn.error")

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

    def chunking_config(self, project: Optional[Project],
                              options: Optional[dict]) -> ChunkingConfig:
        return build_chunking_config(self.settings, project, options)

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
        progress = {"written": False}
        try:
            loaded = self._load(document, file_path, reload)
            chunks, strategy = self._chunk(loaded, config)
            count = self._index(project, document, loaded, chunks, config, progress)
        except Exception as error:
            message = self._failure_message(error, document)
            if previous_status == DocumentStatusEnum.INDEXED.value and not progress["written"]:
                # Nothing was replaced yet: keep the working index, note the failure.
                self.document_model.update_document(
                    document.document_id, status=DocumentStatusEnum.INDEXED.value,
                    error=f"Re-processing failed: {message}")
            else:
                self._cleanup(project, document)
                self.document_model.update_document(
                    document.document_id, status=DocumentStatusEnum.FAILED.value,
                    error=message, chunk_count=0)
            raise

        document = self.document_model.update_document(
            document.document_id,
            status=DocumentStatusEnum.INDEXED.value, error=None, chunk_count=count,
            chunking={**config.to_dict(), "resolved_strategy": strategy},
        )
        self.logger.info(f"Indexed document {document.document_id} ('{document.file_name}'): "
                         f"{count} {strategy} chunks in {time.monotonic() - started:.1f}s")
        return document

    def process_quietly(self, project: Project, document: Document,
                              file_path: Optional[str] = None, chunking: Optional[dict] = None,
                              reload: bool = False, force: bool = False) -> Document:
        """``process`` for background tasks and batches: failures are recorded
        on the document (and logged) instead of raised."""
        try:
            return self.process(project, document, file_path, chunking, reload, force)
        except DocumentBusyError as error:
            self.logger.warning(str(error))
        except Exception:
            pass  # recorded on the document by ``process``
        return self.document_model.get_document(project.project_id, document.document_id) \
            or document

    def _failure_message(self, error: Exception, document: Document) -> str:
        if isinstance(error, EmbeddingError):
            self.logger.error(f"Document {document.document_id}: embedding failed: {error}")
            return "The embedding provider failed; see the server logs."
        if isinstance(error, USER_ERRORS):
            return str(error)
        self.logger.exception(f"Document {document.document_id}: processing failed: {error}")
        return f"Processing failed ({type(error).__name__}); see the server logs."

    def _load(self, document: Document, file_path: Optional[str], reload: bool) -> LoadedDocument:
        if document.sections and not reload:
            return loaded_from_document(document)

        file_path = file_path or self.data_controller.get_document_file_path(document)
        if file_path is None:
            raise ProcessingError(
                "The original file was not kept (FILE_KEEP_ORIGINALS=false) and its text "
                "was never extracted: upload it again.")
        loaded = self.loader_factory.load(file_path, document.file_name)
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

    def _index(self, project: Project, document: Document, loaded: LoadedDocument,
                     chunks: List[Chunk], config: ChunkingConfig, progress: dict) -> int:
        collection_name = project.collection_name
        # Before anything is written: the collection exists and fits the model.
        self.vectordb_controller._ensure_collection(collection_name)

        # Re-processing: drop the previous chunks and vectors first.
        progress["written"] = True
        self._cleanup(project, document)

        rows = [{
            "chunk_index": chunk.chunk_index,
            "chunk_text": chunk.text,
            "chunk_metadata": {**chunk.metadata, "char_start": chunk.char_start,
                               "char_end": chunk.char_end},
        } for chunk in chunks]
        chunk_ids = self.chunk_model.insert_many_chunks(
            project_id=project.project_id, document_id=document.document_id, chunks=rows)

        records = []
        for chunk_id, row in zip(chunk_ids, rows):
            location = {k: v for k, v in row["chunk_metadata"].items()
                        if k not in PAYLOAD_SKIPPED_METADATA}
            records.append({
                **location,
                "chunk_id": chunk_id,
                "project_id": project.project_id,
                "document_id": document.document_id,
                "file_name": document.file_name,
                "chunk_index": row["chunk_index"],
            })
        embedding_texts = None
        if config.contextual_header:
            embedding_texts = [contextual_text(chunk, document.file_name, loaded.metadata)
                               for chunk in chunks]

        inserted = self.vectordb_controller._insert_records(
            collection_name, records, texts=[chunk.text for chunk in chunks], vectors=None,
            record_ids=chunk_ids, batch_size=VECTOR_BATCH_SIZE,
            embedding_texts=embedding_texts,
        )
        if not inserted:
            raise ProcessingError("The vector DB rejected the chunks; see the server logs.")
        return len(chunk_ids)

    def _cleanup(self, project: Project, document: Document) -> None:
        """Remove a document's vectors and chunk rows (best effort for vectors)."""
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

    # ------------------------- previews -------------------------

    def preview_stored(self, project: Project, document: Document,
                             chunking: Optional[dict], limit: int) -> dict:
        """How a document would be chunked with other options (nothing is stored)."""
        if not document.sections:
            raise ProcessingError("The document has not been extracted yet: process it first.")
        return self._preview(loaded_from_document(document),
                             self.chunking_config(project, chunking), limit)

    def preview_file_sync(self, file_path: str, file_name: str,
                                chunking: Optional[dict], limit: int) -> dict:
        loaded = self.loader_factory.load(file_path, file_name)
        preview = self._preview(loaded, self.chunking_config(None, chunking), limit)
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
        lengths = [len(chunk.text) for chunk in chunks]
        return {
            "chunking": {**config.to_dict(), "resolved_strategy": strategy},
            "chunk_count": len(chunks),
            "chars": {"min": min(lengths), "max": max(lengths),
                      "avg": round(sum(lengths) / len(lengths), 1)},
            "chunks": [{
                "chunk_index": chunk.chunk_index,
                "chunk_text": chunk.text,
                "chunk_metadata": {**chunk.metadata, "char_start": chunk.char_start,
                                   "char_end": chunk.char_end},
            } for chunk in chunks[:limit]],
        }
