from typing import Optional


class SourceError(Exception):
    """A source (web page, bucket, object) can not be read. The message is
    shown to the user."""

    def __init__(self, message: str, status_code: Optional[int] = None):
        super().__init__(message)
        # The HTTP status the source answered with, if any.
        self.status_code = status_code


class SourceNotAllowedError(SourceError):
    """Refused by the server's policy: a URL to a private network, a bucket
    not in S3_BUCKETS, a scheme other than http(s)."""


class SourceMissingError(SourceError):
    """The page or object is gone (HTTP 404 / 410, NoSuchKey)."""


class SourceTooLargeError(SourceError):
    """Larger than FILE_MAX_SIZE_MB."""


class SourceUnavailableError(SourceError):
    """The source type can not be used on this server (e.g. boto3 is not
    installed for S3)."""
