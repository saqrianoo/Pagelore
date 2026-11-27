"""Reading objects from S3 and S3-compatible storage (MinIO, Cloudflare R2,
Backblaze B2, Wasabi, ...) for ingestion.

Credentials come from the server's settings only (S3_*), else boto3's
default chain (AWS_* environment variables, ~/.aws, an instance role);
requests never carry them. S3_BUCKETS limits which buckets requests may
read. Needs ``uv sync --extra s3``.
"""
import fnmatch
import hashlib
import os
from dataclasses import dataclass
from datetime import datetime
from typing import Any, BinaryIO, List, Optional, Sequence, Set, Tuple

from .SourceErrors import (SourceError, SourceMissingError, SourceNotAllowedError,
                           SourceTooLargeError, SourceUnavailableError)

READ_BLOCK = 1024 * 1024
_MISSING_CODES = ("NoSuchKey", "404", "NotFound")
_DENIED_CODES = ("AccessDenied", "403", "Forbidden", "AllAccessDisabled",
                 "InvalidAccessKeyId", "SignatureDoesNotMatch")


def s3_uri(bucket: str, key: str) -> str:
    return f"s3://{bucket}/{key}"


def parse_s3_uri(uri: str) -> Tuple[str, str]:
    """``(bucket, key)`` of ``s3://bucket/key``."""
    if not uri.startswith("s3://"):
        raise ValueError(f"Not an s3:// URI: {uri[:200]!r}.")
    bucket, _, key = uri[5:].partition("/")
    if not bucket:
        raise ValueError(f"No bucket in {uri[:200]!r}.")
    return bucket, key


def allowed_buckets(setting: Optional[str]) -> Optional[Set[str]]:
    """S3_BUCKETS as a set; None (any bucket) when empty."""
    buckets = {b.strip() for b in (setting or "").split(",") if b.strip()}
    return buckets or None


def make_s3_client(settings):
    """A boto3 S3 client from the S3_* settings."""
    try:
        import boto3
        from botocore.config import Config
    except ImportError:
        raise SourceUnavailableError("S3 import needs boto3: uv sync --extra s3.")
    addressing = (settings.S3_ADDRESSING_STYLE or "auto").lower()
    if addressing not in ("auto", "path", "virtual"):
        raise SourceUnavailableError(f"S3_ADDRESSING_STYLE must be auto, path or virtual, not "
                                     f"{settings.S3_ADDRESSING_STYLE!r}.")
    kwargs: dict = {"config": Config(s3={"addressing_style": addressing},
                                     retries={"max_attempts": 3, "mode": "standard"})}
    if settings.S3_REGION:
        kwargs["region_name"] = settings.S3_REGION
    if settings.S3_ENDPOINT_URL:
        kwargs["endpoint_url"] = settings.S3_ENDPOINT_URL
    if settings.S3_ACCESS_KEY_ID or settings.S3_SECRET_ACCESS_KEY:
        kwargs["aws_access_key_id"] = settings.S3_ACCESS_KEY_ID
        kwargs["aws_secret_access_key"] = settings.S3_SECRET_ACCESS_KEY
        if settings.S3_SESSION_TOKEN:
            kwargs["aws_session_token"] = settings.S3_SESSION_TOKEN
    return boto3.client("s3", **kwargs)


@dataclass
class S3Object:
    bucket: str
    key: str
    size: int
    etag: Optional[str] = None
    last_modified: Optional[str] = None     # ISO 8601
    version_id: Optional[str] = None

    @property
    def uri(self) -> str:
        return s3_uri(self.bucket, self.key)

    def info(self) -> dict:
        """What is stored as the document's source_info."""
        info = {"bucket": self.bucket, "key": self.key, "etag": self.etag,
                "last_modified": self.last_modified, "version_id": self.version_id,
                "size": self.size}
        return {k: v for k, v in info.items() if v is not None}


def _iso(value: Any) -> Optional[str]:
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value) if value is not None else None


def _etag(value: Optional[str]) -> Optional[str]:
    return value.strip('"') if value else None


def _matches(key: str, patterns: Sequence[str]) -> bool:
    name = key.rsplit("/", 1)[-1]
    return any(fnmatch.fnmatchcase(key, p) or fnmatch.fnmatchcase(name, p) for p in patterns)


class S3Reader:
    """Lists and downloads objects with a boto3 client (or a fake one with
    ``get_paginator``, ``head_object`` and ``get_object``)."""

    def __init__(self, client, buckets: Optional[Set[str]] = None):
        self.client = client
        self.buckets = buckets

    @classmethod
    def from_settings(cls, settings, client=None) -> "S3Reader":
        return cls(client if client is not None else make_s3_client(settings),
                   allowed_buckets(settings.S3_BUCKETS))

    def check_bucket(self, bucket: str) -> None:
        if not bucket:
            raise ValueError("bucket is required.")
        if self.buckets is not None and bucket not in self.buckets:
            raise SourceNotAllowedError(f"Bucket '{bucket}' is not in S3_BUCKETS.")

    def _error(self, error: Exception, what: str) -> SourceError:
        """A boto / client error as a SourceError (the caller raises it)."""
        response = getattr(error, "response", None)
        code = str(((response or {}).get("Error") or {}).get("Code", "")) if \
            isinstance(response, dict) else ""
        if code in _MISSING_CODES:
            return SourceMissingError(f"{what}: not found.", 404)
        if code == "NoSuchBucket":
            return SourceError(f"{what}: the bucket does not exist.", 404)
        if code in _DENIED_CODES:
            return SourceError(f"{what}: access denied for the configured S3 credentials.",
                               403)
        detail = code or type(error).__name__
        return SourceError(f"{what}: S3 request failed ({detail}).")

    def list_objects(self, bucket: str, prefix: str = "", keys: Optional[Sequence[str]] = None,
                     include: Sequence[str] = (), exclude: Sequence[str] = (),
                     max_objects: int = 1000) -> Tuple[List[S3Object], bool]:
        """Objects under ``prefix`` (or exactly ``keys``) matching the key
        globs, without "folder" markers; ``(objects, truncated)``, truncated
        when more than ``max_objects`` matched."""
        self.check_bucket(bucket)
        objects: List[S3Object] = []
        if keys:
            for key in keys:
                if len(objects) >= max_objects:
                    return objects, True
                objects.append(self.head(bucket, key))
            return objects, False
        try:
            pages = self.client.get_paginator("list_objects_v2").paginate(
                Bucket=bucket, Prefix=prefix or "")
            for page in pages:
                for item in page.get("Contents") or []:
                    key = item["Key"]
                    if key.endswith("/"):
                        continue
                    if (include and not _matches(key, include)) or \
                            (exclude and _matches(key, exclude)):
                        continue
                    if len(objects) >= max_objects:
                        return objects, True
                    objects.append(S3Object(bucket, key, int(item.get("Size") or 0),
                                            _etag(item.get("ETag")),
                                            _iso(item.get("LastModified"))))
        except SourceError:
            raise
        except Exception as error:
            raise self._error(error, f"s3://{bucket}/{prefix or ''}")
        return objects, False

    def head(self, bucket: str, key: str) -> S3Object:
        self.check_bucket(bucket)
        if not key or key.endswith("/"):
            raise ValueError(f"Not an object key: {key!r}.")
        try:
            head = self.client.head_object(Bucket=bucket, Key=key)
        except Exception as error:
            raise self._error(error, s3_uri(bucket, key))
        return S3Object(bucket, key, int(head.get("ContentLength") or 0),
                        _etag(head.get("ETag")), _iso(head.get("LastModified")),
                        head.get("VersionId"))

    def download(self, obj: S3Object, path: str, max_bytes: int) -> Tuple[int, str]:
        """Write the object to ``path``; returns (size, sha256)."""
        self.check_bucket(obj.bucket)
        if obj.size > max_bytes:
            raise SourceTooLargeError(f"{obj.uri} is larger than {max_bytes // (1024 * 1024)} MB "
                                      "(FILE_MAX_SIZE_MB).")
        try:
            body: BinaryIO = self.client.get_object(Bucket=obj.bucket, Key=obj.key)["Body"]
        except Exception as error:
            raise self._error(error, obj.uri)
        digest = hashlib.sha256()
        size = 0
        try:
            with open(path, "wb") as out:
                while True:
                    block = body.read(READ_BLOCK)
                    if not block:
                        break
                    size += len(block)
                    if size > max_bytes:
                        raise SourceTooLargeError(
                            f"{obj.uri} is larger than {max_bytes // (1024 * 1024)} MB "
                            "(FILE_MAX_SIZE_MB).")
                    digest.update(block)
                    out.write(block)
        except SourceError:
            os.remove(path)
            raise
        except Exception as error:
            if os.path.exists(path):
                os.remove(path)
            raise self._error(error, obj.uri)
        finally:
            close = getattr(body, "close", None)
            if close is not None:
                close()
        return size, digest.hexdigest()
