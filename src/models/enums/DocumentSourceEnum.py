from enum import Enum


class DocumentSourceEnum(Enum):
    """``documents.source``: where a document came from."""

    # A file uploaded to POST .../documents (or a file inside an uploaded archive).
    UPLOAD = "upload"
    # Text, Markdown, HTML or JSON sent in a request body (POST .../documents/text).
    TEXT = "text"
    # A web page or file fetched from a URL, possibly found by crawling (POST .../documents/url).
    URL = "url"
    # An object read from an S3 (or S3-compatible) bucket (POST .../documents/s3).
    S3 = "s3"


class OnConflictEnum(Enum):
    """What to do when the project already has a document with the same
    ``external_id`` (and different content)."""

    # Store it as the next version; once it is indexed, the older versions
    # are deleted completely (chunks, vectors and kept file).
    NEW_VERSION = "new_version"
    # Keep the existing document; store nothing.
    SKIP = "skip"
    # Store it as another document with the same external_id; neither replaces the other.
    KEEP_BOTH = "keep_both"
