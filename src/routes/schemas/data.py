from datetime import datetime
from typing import Annotated, Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from stores.chunking.ChunkerInterface import MAX_CHUNK_SIZE, MIN_CHUNK_SIZE
from stores.graph.settings import MAX_ENTITY_TYPES, clean_entity_type
from .access import DocumentAccessOut
from .vectordb import COLLECTION_NAME_PATTERN

ProjectName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1,
                                               max_length=128)]
Description = Annotated[str, StringConstraints(max_length=10_000)]
TextSearchLanguage = Annotated[str, StringConstraints(strip_whitespace=True, to_lower=True,
                                                     min_length=1, max_length=63)]

Strategy = Literal["auto", "fixed", "token", "recursive", "sentence", "paragraph", "page",
                   "markdown", "code", "semantic", "table", "json"]


# ------------------------- chunking -------------------------

class ChunkingOptions(BaseModel):
    """Chunking options; unset ones fall back to the project's, then to the
    CHUNKING_* / CHUNK_* settings. ``GET /api/v1/data/file-types`` lists the
    strategies."""

    model_config = ConfigDict(extra="forbid")

    extractor: Optional[Literal["native", "docling"]] = Field(
        None, description="Main text extractor: native (Pagelore's loaders) or docling "
                          "(Docling for every file type it reads, the native loaders for "
                          "the rest). A document extracted with another one is extracted "
                          "again from its kept file.")
    strategy: Optional[Strategy] = Field(
        None, description="auto picks by file type: markdown, code, table, json, page "
                          "for slides, recursive otherwise.")
    chunk_size: Optional[int] = Field(None, ge=MIN_CHUNK_SIZE, le=MAX_CHUNK_SIZE,
                                      description="In length_unit.")
    chunk_overlap: Optional[int] = Field(None, ge=0, description="Smaller than chunk_size.")
    length_unit: Optional[Literal["chars", "tokens"]] = Field(
        None, description="tokens counts with tiktoken (uv sync --extra tiktoken).")
    token_encoding: Optional[str] = Field(None, max_length=64,
                                          description="tiktoken encoding, e.g. cl100k_base, o200k_base.")
    separators: Optional[List[Annotated[str, StringConstraints(max_length=200)]]] = Field(
        None, min_length=1, max_length=50,
        description="recursive: separators tried in order (\"\" splits anywhere).")
    separators_regex: Optional[bool] = Field(None, description="The separators are regexes.")
    language: Optional[str] = Field(
        None, max_length=32,
        description="code: python, javascript, typescript, go, rust, java, ... "
                    "(default: from the file extension).")
    rows_per_chunk: Optional[int] = Field(None, ge=1, le=100_000,
                                          description="table: fixed rows per chunk "
                                                      "(default: fill chunk_size).")
    table_format: Optional[Literal["csv", "markdown", "key_value"]] = None
    semantic_threshold_type: Optional[Literal["percentile", "standard_deviation",
                                              "interquartile", "gradient"]] = None
    semantic_threshold_amount: Optional[float] = Field(None, ge=0)
    semantic_buffer_size: Optional[int] = Field(None, ge=0, le=10)
    contextual_header: Optional[bool] = Field(
        None, description="Embed each chunk with a header naming its file, title, page and "
                          "section (the stored text stays clean).")
    llm_context: Optional[bool] = Field(
        None, description="Contextual retrieval: the configured LLM (LLM_PROVIDER) writes a "
                          "short context situating each chunk in its document, embedded and "
                          "keyword-indexed with the chunk (returned as chunk_context). One "
                          "LLM call per chunk; unchanged chunks reuse their context.")
    parent_chunk_size: Optional[int] = Field(
        None, ge=0, le=MAX_CHUNK_SIZE,
        description="Small-to-big retrieval: also group consecutive chunks into parents of "
                    "about this size (length_unit, larger than chunk_size). The chunks are "
                    "searched; results return their parent. 0 = no parents.")

    def to_options(self) -> Dict[str, Any]:
        return self.model_dump(exclude_none=True)


# ------------------------- projects -------------------------

class GraphSettingsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: Optional[bool] = Field(
        None, description="The project has a knowledge graph: POST .../graph/build extracts "
                          "it from the indexed chunks, and retrieval may use it (graph option).")
    extractor: Optional[Literal["llm", "gliner", "rules"]] = Field(
        None, description="llm (default): the configured LLM lists each chunk's entities and "
                          "relations. gliner: a local named entity model (the gliner extra) "
                          "finds entities of entity_types in any language, related when in "
                          "the same sentence. rules: no model; capitalized names, acronyms, "
                          "quoted terms and identifiers, related when in the same sentence "
                          "(weak on scripts without letter case, such as Arabic).")
    entity_types: Optional[List[str]] = Field(
        None, description="Entity types the llm and gliner extractors assign (the llm one "
                          "gives others 'other'). Default: person, organization, location, "
                          "product, event, concept.")
    max_entities_per_chunk: Optional[int] = Field(
        None, ge=1, le=100, description="The most entities one chunk adds (default 20).")
    auto_build: Optional[bool] = Field(
        None, description="Ingestion that adds or changes documents queues a graph build of "
                          "the new chunks (default false; with the llm extractor each upload "
                          "then costs LLM calls).")

    @field_validator("entity_types")
    @classmethod
    def _valid_entity_types(cls, value):
        # Checked here so a bad type is a 422 like any other invalid field.
        if value is not None:
            types = dict.fromkeys(clean_entity_type(t) for t in value)
            if not 1 <= len(types) <= MAX_ENTITY_TYPES:
                raise ValueError(f"Give 1 to {MAX_ENTITY_TYPES} entity types.")
        return value

    def to_options(self) -> Dict[str, Any]:
        return self.model_dump(exclude_none=True)


class CreateProjectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_name: ProjectName
    description: Optional[Description] = None
    collection_name: Optional[Annotated[str, StringConstraints(pattern=COLLECTION_NAME_PATTERN)]] = Field(
        None, description="Vector DB collection; default pagelore_project_<id>. Projects "
                          "naming the same collection share it.")
    chunking: Optional[ChunkingOptions] = Field(
        None, description="Default chunking for this project's uploads.")
    text_search_language: Optional[TextSearchLanguage] = Field(
        None, description="Postgres text search configuration of the keyword index: english, "
                          "arabic, french, ..., or simple (no stemming, any language). "
                          "Default: TEXT_SEARCH_LANGUAGE (arabic_english: Arabic and English "
                          "words each stemmed in their language). "
                          "GET /api/v1/data/text-search-languages lists them.")
    graph: Optional[GraphSettingsRequest] = Field(
        None, description="Knowledge graph settings (off by default).")


class UpdateProjectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_name: Optional[ProjectName] = None
    description: Optional[Description] = None
    chunking: Optional[ChunkingOptions] = Field(
        None, description="Replaces the project's chunking options ({} resets them). "
                          "Applies to new uploads and re-processing.")
    text_search_language: Optional[TextSearchLanguage] = Field(
        None, description="Rebuilds the keyword index of the project's chunks in this "
                          "language (no re-embedding).")
    graph: Optional[GraphSettingsRequest] = Field(
        None, description="Changes the knowledge graph settings given (the others are kept). "
                          "A new extractor or entity types apply to chunks extracted from now "
                          "on; POST .../graph/build with rebuild to apply them to all.")


class ProjectResponse(BaseModel):
    project_id: int
    project_name: str
    description: Optional[str] = None
    collection_name: Optional[str] = None
    chunking: Optional[Dict[str, Any]] = None
    text_search_language: str
    graph: Optional[Dict[str, Any]] = None
    created_at: datetime
    updated_at: datetime


class TextSearchLanguagesResponse(BaseModel):
    default: str = Field(description="TEXT_SEARCH_LANGUAGE: the language of new projects.")
    languages: List[str]


class ProjectListResponse(BaseModel):
    projects: List[ProjectResponse]
    total: int
    page: int
    page_size: int


# ------------------------- documents -------------------------

class ReplacingDocument(BaseModel):
    document_id: int
    file_name: str
    content_date: Optional[datetime] = None


class DocumentResponse(BaseModel):
    document_id: int
    project_id: int
    file_name: str
    file_extension: Optional[str] = None
    mime_type: Optional[str] = None
    file_size: int
    file_hash: str
    loader: Optional[str] = None
    status: str = Field(description="pending | processing | indexed | failed")
    error: Optional[str] = None
    content_type: Optional[str] = None
    page_unit: Optional[str] = Field(None, description="What page numbers count: page, slide, "
                                                       "sheet, table, chapter, message, cell, frame.")
    document_metadata: Optional[Dict[str, Any]] = Field(
        None, description="Metadata extracted from the file (title, author, pages, ...), and "
                          "the typed fields of an email, chat or ticket (filterable like your "
                          "metadata).")
    metadata: Dict[str, Any] = Field(
        default_factory=dict, description="Your metadata (filterable in retrieval).")
    source: str = Field("upload", description="upload | text | url | s3")
    source_uri: Optional[str] = Field(None, description="The URL (after redirects) or "
                                                        "s3://bucket/key it was read from.")
    source_info: Optional[Dict[str, Any]] = Field(
        None, description="ETag, Last-Modified, content type, fetch time, ...")
    external_id: Optional[str] = Field(
        None, description="The key versions share: your id, else the file name, URL or "
                          "s3:// URI.")
    version: int = 1
    content_date: Optional[datetime] = Field(
        None, description="When the content last changed, as far as known: your `last_date` or "
                          "`date` metadata, the last message of an email or chat, a ticket's "
                          "last update, the date in the file, or the web server's or S3's.")
    replaced_by: Optional[List[ReplacingDocument]] = Field(
        None, description="The current documents that replace it: those that name its "
                          "external_id in their `replaces` metadata. Null in the results of "
                          "an upload or import, which don't look them up.")
    chunk_count: int
    job_id: Optional[int] = Field(None, description="The background job that last processed "
                                                    "it (null: processed by a request); "
                                                    "with background=true, the job queued "
                                                    "to process it.")
    chunking: Optional[Dict[str, Any]] = Field(None, description="The options used, with "
                                                                 "resolved_strategy.")
    stale: Optional[bool] = Field(
        None, description="Indexed, but into another collection than the one in use now (the "
                          "vector DB or embedding model changed, or the collection was "
                          "recreated): search does not find it until re-indexed. Null when "
                          "not indexed or unknown.")
    access: Optional[DocumentAccessOut] = Field(
        None, description="Who may see it (null for callers restricted to a user / groups).")
    created_at: datetime
    updated_at: datetime
    sections: Optional[List[Dict[str, Any]]] = Field(
        None, description="The extracted text, with each section's page / title / times "
                          "(with_sections=true).")


class DocumentListResponse(BaseModel):
    documents: List[DocumentResponse]
    total: int
    page: int
    page_size: int


class DocumentGroup(BaseModel):
    value: Any = Field(description="The folder, source, file extension, month (YYYY-MM, UTC), "
                                   "metadata key or metadata value. Null: directly in the "
                                   "folder, or without a value.")
    documents: int


class DocumentCountsResponse(BaseModel):
    by: str
    total: int = Field(description="Documents that match the filters.")
    groups: List[DocumentGroup] = Field(description="Biggest first; months newest first.")
    groups_total: int = Field(description="All the groups, also those past limit.")


class UploadResult(BaseModel):
    file_name: str
    status: str = Field(description="indexed | created (not processed yet) | duplicate (the "
                                    "project has this content) | skipped (on_conflict=skip) | "
                                    "unchanged (the page / object did not change) | missing "
                                    "(HTTP 404 / 410, no such key) | deleted (sync with "
                                    "delete_missing) | unsupported | rejected | failed")
    file_size: Optional[int] = None
    archive: Optional[str] = Field(None, description="The uploaded archive it came from.")
    source_uri: Optional[str] = Field(None, description="The URL or s3:// URI it was read "
                                                        "from.")
    replaces: List[int] = Field(
        default_factory=list, description="Older versions (same external_id) this document "
                                          "replaces: deleted once it is indexed.")
    message: Optional[str] = None
    document: Optional[DocumentResponse] = None


class UploadResponse(BaseModel):
    project_id: int
    results: List[UploadResult] = Field(description="One per file, page or object (empty "
                                                    "when a web / S3 import runs in the "
                                                    "background).")
    counts: Dict[str, int]
    processing: Literal["inline", "background", "none"]
    job_id: Optional[int] = Field(None, description="The background job doing the work "
                                                    "(processing=background): poll GET "
                                                    "/projects/{id}/jobs/{job_id}.")
    stats: Dict[str, int] = Field(default_factory=dict,
                                  description="Web crawl / S3 listing / sync counters.")
    warnings: List[str] = Field(default_factory=list)


class ProcessRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reload: bool = Field(False, description="Extract the text from the file again (needs the "
                                            "kept original) instead of re-chunking the stored text.")
    force: bool = Field(False, description="Process even if it is marked processing "
                                           "(a crash left it stuck).")
    background: bool = Field(False, description="Return at once; poll the document's status.")
    chunking: Optional[ChunkingOptions] = None


class PreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chunking: Optional[ChunkingOptions] = None
    limit: int = Field(20, ge=1, le=500, description="Chunks returned.")


# ------------------------- chunks -------------------------

class ChunkResponse(BaseModel):
    chunk_id: int
    project_id: int
    document_id: int
    parent_id: Optional[int] = Field(
        None, description="Its parent chunk (documents chunked with parent_chunk_size).")
    chunk_index: int
    chunk_text: str
    chunk_context: Optional[str] = Field(
        None, description="The LLM-written context indexed with the chunk (llm_context).")
    chunk_metadata: Optional[Dict[str, Any]] = Field(
        None, description="page_start / page_end / page_unit, char_start / char_end, titles, "
                          "headings, start_time / end_time, row_start / row_end, ...")
    created_at: datetime


class ParentChunkResponse(BaseModel):
    parent_id: int
    project_id: int
    document_id: int
    parent_index: int
    parent_text: str
    parent_metadata: Optional[Dict[str, Any]] = Field(
        None, description="Its chunks' locations combined, and chunk_start / chunk_end: "
                          "the chunk_index range of its chunks.")
    created_at: datetime


class ParentChunkListResponse(BaseModel):
    parents: List[ParentChunkResponse]
    total: int
    page: int
    page_size: int


class ChunkListResponse(BaseModel):
    chunks: List[ChunkResponse]
    total: int
    page: int
    page_size: int


class PreviewChunk(BaseModel):
    chunk_index: int
    chunk_text: str
    chunk_metadata: Dict[str, Any]
    parent_index: Optional[int] = None


class PreviewParent(BaseModel):
    parent_index: int
    parent_text: str
    parent_metadata: Dict[str, Any]


class PreviewResponse(BaseModel):
    chunking: Dict[str, Any]
    chunk_count: int
    chars: Dict[str, float] = Field(description="min / max / avg chunk length in characters.")
    chunks: List[PreviewChunk]
    parent_count: Optional[int] = Field(None, description="With parent_chunk_size.")
    parent_chars: Optional[Dict[str, float]] = Field(
        None, description="min / max / avg parent length in characters.")
    parents: Optional[List[PreviewParent]] = None
    document: Optional[Dict[str, Any]] = None


# ------------------------- file types -------------------------

class FileTypeInfo(BaseModel):
    loader: str
    description: str
    extensions: List[str]
    content_type: Optional[str] = None
    page_unit: Optional[str] = None
    available: bool
    missing: List[str]
    extra: Optional[str] = None


class StrategyInfo(BaseModel):
    strategy: str
    description: str
    needs_embeddings: bool


class FileTypesResponse(BaseModel):
    file_types: List[FileTypeInfo]
    chunking_strategies: List[StrategyInfo]
    chunking_defaults: Dict[str, Any]
    limits: Dict[str, Any]


class EmbeddingInfo(BaseModel):
    provider: Optional[str] = None
    model: Optional[str] = None
    size: int


class IndexStatusResponse(BaseModel):
    project_id: int
    collection_name: str
    vector_db_backend: str
    configured_embedding: EmbeddingInfo
    collection_exists: bool
    collection_embedding: Optional[EmbeddingInfo] = Field(
        None, description="The model the collection was created for, as recorded.")
    problem: Optional[Literal["missing", "model_mismatch", "unregistered",
                              "external_vectors"]] = Field(
        None, description="Why the collection can not be used as it is (null: it can).")
    message: Optional[str] = None
    documents: Dict[str, int] = Field(
        description="Documents per state: pending, processing, indexed (into the current "
                    "collection), stale (indexed elsewhere), failed.")
    needs_reindex: bool


class ReindexRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    all: bool = Field(False, description="Re-process every processed document, not only the "
                                         "stale and failed ones (e.g. with new chunking).")
    chunking: Optional[ChunkingOptions] = Field(
        None, description="Options for every document (merged over the project's). Default: "
                          "each document keeps the options it was last indexed with.")
    reload: bool = Field(False, description="Extract again from the kept files instead of "
                                            "the stored text.")
    force: bool = Field(False, description="Also take documents stuck in 'processing'.")
    recreate_shared: bool = Field(
        False, description="Allow recreating a collection other projects share (their "
                           "vectors are dropped too).")
    background: bool = Field(False, description="Return at once and process afterwards; "
                                                "poll GET .../index.")


class ReindexResult(BaseModel):
    document_id: int
    file_name: str
    status: str
    chunk_count: int
    error: Optional[str] = None


class ReindexSkipped(BaseModel):
    document_id: int
    file_name: str
    reason: str


class ReindexResponse(BaseModel):
    project_id: int
    collection: Literal["kept", "created", "recreated"] = Field(
        description="created: it was missing from the vector DB; recreated: it belonged to "
                    "another embedding model, and its old vectors were dropped.")
    processing: Literal["inline", "background", "none"]
    job_id: Optional[int] = Field(None, description="The background job doing the work "
                                                    "(processing=background): poll GET "
                                                    "/projects/{id}/jobs/{job_id}.")
    targets: int = Field(description="Documents re-processed (or queued).")
    counts: Dict[str, int] = Field(description="Resulting document statuses (inline only).")
    results: List[ReindexResult]
    skipped: List[ReindexSkipped]
    index: Optional[IndexStatusResponse] = Field(
        None, description="The index state afterwards (inline only).")
