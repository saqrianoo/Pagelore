"""Logging: one format for the app, Uvicorn and the libraries, with the
request, job and trace ids on every line.

- LOG_FORMAT=json: one JSON object per line (for Loki, Elasticsearch,
  CloudWatch, ...); text: readable lines for a terminal.
- LOG_LEVEL: DEBUG logs every provider call and SQL-free step too.
- Fields passed as ``extra={...}`` become JSON keys (text: ``key=value``).
- Each request gets an id (its ``X-Request-ID`` header if it sends a valid
  one), returned in the response's ``X-Request-ID``; background jobs log
  their ``job_id``; with tracing, ``trace_id`` and ``span_id`` link a line
  to its trace.
"""
import json
import logging
import re
import sys
import time
from contextvars import ContextVar
from typing import Any, Dict, Optional

from . import tracing

request_id_var: ContextVar[Optional[str]] = ContextVar("request_id", default=None)

REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._:\-]{1,128}$")
# The attributes every LogRecord has; anything else came from ``extra``.
_STANDARD = set(vars(logging.LogRecord("", 0, "", 0, "", None, None))) | {
    "message", "asctime", "request_id", "trace_id", "span_id", "job_id", "taskName"}
# Libraries that log every call at INFO: quiet unless LOG_LEVEL=DEBUG.
_CHATTY = ("httpx", "httpcore", "urllib3", "botocore", "s3transfer", "huggingface_hub",
           "sentence_transformers", "filelock", "mcp.server.streamable_http_manager",
           "mcp.server.lowlevel.server")


def _job_id() -> Optional[int]:
    try:
        from models.JobModel import current_job_id
    except Exception:  # (logging during an import of models)
        return None
    return current_job_id.get()


class ContextFilter(logging.Filter):
    """Adds request_id, job_id, trace_id and span_id to each record."""

    def filter(self, record: logging.LogRecord) -> bool:
        if not hasattr(record, "request_id"):
            record.request_id = request_id_var.get()
        if not hasattr(record, "job_id"):
            record.job_id = _job_id()
        if not hasattr(record, "trace_id"):
            record.trace_id, record.span_id = tracing.current_ids()
        return True


# Extras that only repeat the message (Uvicorn's colored copy of it).
_SKIPPED_EXTRAS = {"color_message"}


def _extras(record: logging.LogRecord) -> Dict[str, Any]:
    return {key: value for key, value in vars(record).items()
            if key not in _STANDARD and key not in _SKIPPED_EXTRAS
            and not key.startswith("_")}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry: Dict[str, Any] = {
            "time": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created))
                    + f".{int(record.msecs):03d}Z",
            "level": record.levelname.lower(),
            "logger": record.name,
            "message": record.getMessage(),
        }
        for key in ("request_id", "job_id", "trace_id", "span_id"):
            value = getattr(record, key, None)
            if value is not None:
                entry[key] = value
        entry.update(_extras(record))
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
            entry.setdefault("error_type", record.exc_info[0].__name__
                             if record.exc_info[0] else None)
        if record.stack_info:
            entry["stack"] = self.formatStack(record.stack_info)
        return json.dumps(entry, ensure_ascii=False, default=str)


class TextFormatter(logging.Formatter):
    def __init__(self):
        super().__init__("%(asctime)s %(levelname)-7s %(name)s: %(message)s")

    def format(self, record: logging.LogRecord) -> str:
        line = super().format(record)
        context = [f"{key}={getattr(record, key)}" for key in ("request_id", "job_id")
                   if getattr(record, key, None) is not None]
        context += [f"{key}={value}" for key, value in _extras(record).items()]
        if context:
            first, newline, rest = line.partition("\n")  # after the message, before a traceback
            line = f"{first} [{' '.join(context)}]{newline}{rest}"
        return line


# LOG_QUERY_TEXT: search logs carry the query text (else only its length).
_log_query_text = False


def log_query_text() -> bool:
    return _log_query_text


def configure_logging(settings, stream=None) -> logging.Handler:
    """Send every log record (the app's, Uvicorn's, the libraries') through
    one handler in LOG_FORMAT. Safe to call again: it replaces its handler."""
    global _log_query_text
    _log_query_text = bool(getattr(settings, "LOG_QUERY_TEXT", False))
    level = logging.getLevelName(str(getattr(settings, "LOG_LEVEL", "INFO")).upper())
    if not isinstance(level, int):
        level = logging.INFO
    handler = logging.StreamHandler(stream or sys.stderr)
    handler.setFormatter(JsonFormatter() if str(getattr(settings, "LOG_FORMAT", "text"))
                         .lower() == "json" else TextFormatter())
    handler.addFilter(ContextFilter())
    handler._pagelore = True  # type: ignore[attr-defined]

    root = logging.getLogger()
    for old in [h for h in root.handlers if getattr(h, "_pagelore", False)]:
        root.removeHandler(old)
    root.addHandler(handler)
    root.setLevel(level)

    # Uvicorn's own handlers would print a second, differently formatted copy.
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.handlers = []
        uvicorn_logger.propagate = True
        uvicorn_logger.setLevel(logging.NOTSET)
    # Pagelore logs each request itself (with more fields).
    logging.getLogger("uvicorn.access").disabled = bool(getattr(settings, "LOG_ACCESS", True))
    for name in _CHATTY:
        logging.getLogger(name).setLevel(logging.DEBUG if level <= logging.DEBUG
                                         else logging.WARNING)
    return handler


def new_request_id(incoming: Optional[str]) -> str:
    if incoming and REQUEST_ID_PATTERN.match(incoming):
        return incoming
    import uuid
    return uuid.uuid4().hex
