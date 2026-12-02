"""Requests for documents from text, web pages and S3, sync, and document
updates (metadata, external_id, access)."""
from typing import Annotated, Any, Dict, List, Literal, Optional

from pydantic import (AfterValidator, BaseModel, ConfigDict, Field, StringConstraints,
                      field_validator, model_validator)

from models.metadata_filter import validate_metadata
from .access import ACCESS_DESCRIPTION, DocumentAccess
from .data import ChunkingOptions

OnConflict = Literal["new_version", "skip", "keep_both"]
ExternalId = Annotated[str, StringConstraints(min_length=1, max_length=2048)]
Glob = Annotated[str, StringConstraints(min_length=1, max_length=512)]

METADATA_DESCRIPTION = ("Your metadata: an object of strings, numbers, booleans, nulls or "
                        "lists of those (at most 64 keys, 16 KB). Omitted: a new version keeps "
                        "the previous version's.")
ON_CONFLICT_DESCRIPTION = (
    "When the project has a document with the same external_id: new_version (default; the "
    "older versions are deleted once the new one is indexed), skip, or keep_both.")

Metadata = Annotated[Dict[str, Any], AfterValidator(validate_metadata)]


class _IngestOptions(BaseModel):
    metadata: Optional[Metadata] = Field(None, description=METADATA_DESCRIPTION)
    on_conflict: OnConflict = Field("new_version", description=ON_CONFLICT_DESCRIPTION)
    access: Optional[DocumentAccess] = Field(None, description=ACCESS_DESCRIPTION)
    chunking: Optional[ChunkingOptions] = None
    process: bool = Field(True, description="Extract, chunk and index (false: only store).")
    background: bool = Field(False, description="Return at once and do the work afterwards; "
                                                "poll the project's documents.")


class TextItem(BaseModel):
    """One document: ``text`` (plain text, Markdown or HTML) or ``json``."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    text: Optional[str] = None
    json_value: Optional[Any] = Field(None, alias="json",
                                      description="Any JSON value, stored as a .json document "
                                                  "(chunked by the json strategy).")
    format: Optional[Literal["text", "markdown", "html"]] = Field(
        None, description="How text is read. Omitted: by file_name's extension, else text.")
    file_name: Optional[Annotated[str, StringConstraints(min_length=1, max_length=512)]] = Field(
        None, description="Shown in results and citations. Omitted: text-<hash>.<ext>.")
    external_id: Optional[ExternalId] = Field(
        None, description="Your id for it: sending it again makes a new version. Omitted: the "
                          "file name (each different text gets its own name by default).")
    metadata: Optional[Metadata] = Field(
        None, description="Merged over the request's metadata.")
    access: Optional[DocumentAccess] = Field(
        None, description="Who may see this document (instead of the request's access).")

    @model_validator(mode="after")
    def _one_body(self):
        if (self.text is None) == ("json_value" not in self.model_fields_set):
            raise ValueError("Give either text or json.")
        if self.text is not None and not self.text.strip():
            raise ValueError("text is empty.")
        if "json_value" in self.model_fields_set and self.format is not None:
            raise ValueError("format applies to text, not json.")
        return self


class TextIngestRequest(_IngestOptions):
    model_config = ConfigDict(extra="forbid")

    items: List[TextItem] = Field(min_length=1, max_length=1000)


class UrlIngestRequest(_IngestOptions):
    model_config = ConfigDict(extra="forbid")

    urls: List[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1,
                                                max_length=2048)]] = Field(
        min_length=1, max_length=100,
        description="Pages, files or XML sitemaps (their pages are imported).")
    max_depth: int = Field(0, ge=0, le=10, description="Follow links this many clicks away "
                                                       "(0: only the given URLs).")
    max_pages: Optional[int] = Field(None, ge=1, description="Most pages fetched (at most "
                                                             "URL_MAX_PAGES, the default).")
    same_domain: bool = Field(True, description="Follow links only on the given URLs' hosts "
                                                "(www. included).")
    include: List[Glob] = Field(default_factory=list, max_length=50,
                                description="Only URLs matching one of these globs, on the "
                                            "full URL or its path (e.g. /docs/*).")
    exclude: List[Glob] = Field(default_factory=list, max_length=50,
                                description="Skip URLs matching any of these globs.")
    use_sitemaps: bool = Field(False, description="Also import the pages of each site's "
                                                  "sitemaps (robots.txt, else /sitemap.xml).")
    respect_robots_txt: bool = Field(True, description="Obey robots.txt (and its crawl delay) "
                                                       "and robots meta tags.")


class S3IngestRequest(_IngestOptions):
    model_config = ConfigDict(extra="forbid")

    bucket: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1,
                                             max_length=255)]
    prefix: Annotated[str, StringConstraints(max_length=1024)] = Field(
        "", description="Import every object under it (\"\": the whole bucket).")
    keys: Optional[List[Annotated[str, StringConstraints(min_length=1, max_length=1024)]]] = \
        Field(None, min_length=1, max_length=1000, description="Exactly these objects instead "
                                                              "of a prefix.")
    include: List[Glob] = Field(default_factory=list, max_length=50,
                                description="Only keys matching one of these globs (on the "
                                            "key or its last part, e.g. *.pdf).")
    exclude: List[Glob] = Field(default_factory=list, max_length=50)
    max_objects: Optional[int] = Field(None, ge=1, description="At most S3_MAX_OBJECTS, the "
                                                               "default.")

    @model_validator(mode="after")
    def _prefix_or_keys(self):
        if self.keys and (self.prefix or self.include or self.exclude):
            raise ValueError("Give keys, or a prefix with include / exclude, not both.")
        return self


class SyncRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document_ids: Optional[List[int]] = Field(
        None, min_length=1, max_length=10_000,
        description="Only these documents (default: every web and S3 document).")
    delete_missing: bool = Field(False, description="Delete documents whose page or object is "
                                                    "gone (HTTP 404 / 410, no such key).")
    background: bool = Field(False, description="Return at once and sync afterwards.")


class UpdateDocumentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    metadata: Optional[Dict[str, Any]] = Field(
        None, description="Merged into the document's metadata; a null value removes the key.")
    replace_metadata: bool = Field(False, description="Replace the metadata instead of "
                                                      "merging.")
    external_id: Optional[ExternalId] = Field(
        None, description="A new key (not used by another document of the project); the "
                          "document becomes version 1 of it.")
    access: Optional[DocumentAccess] = Field(
        None, description="Who may see the document (every version of it); replaces its "
                          "access.")

    @field_validator("metadata")
    @classmethod
    def _check(cls, value):
        if value is None:
            return None
        # Null values are removals when merging; check the rest.
        validate_metadata({k: v for k, v in value.items() if v is not None})
        validate_metadata({k: None for k in value})  # the keys
        return value

    @model_validator(mode="after")
    def _something(self):
        if self.metadata is None and self.external_id is None and self.access is None:
            raise ValueError("Give metadata, external_id and / or access.")
        return self
