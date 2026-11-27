"""OpenAPI schema tweaks for the /docs page."""
from typing import Any, Callable, Dict

from fastapi import FastAPI


def _mark_file_fields(node: Any) -> None:
    """FastAPI describes an upload as ``{"type": "string", "contentMediaType":
    "application/octet-stream"}`` (OpenAPI 3.1). Swagger UI shows that as a
    text box, and for a list of files (``List[UploadFile]``) sends the typed
    text instead of a file. Adding ``format: binary`` makes it show file
    pickers; clients that read ``contentMediaType`` are not affected."""
    if isinstance(node, dict):
        if (node.get("type") == "string"
                and node.get("contentMediaType") == "application/octet-stream"):
            node.setdefault("format", "binary")
        for value in node.values():
            _mark_file_fields(value)
    elif isinstance(node, list):
        for value in node:
            _mark_file_fields(value)


def openapi_with_file_pickers(app: FastAPI) -> Callable[[], Dict[str, Any]]:
    """An ``app.openapi`` replacement: the default schema with file fields
    marked, built once."""

    def openapi() -> Dict[str, Any]:
        if app.openapi_schema is None:
            _mark_file_fields(FastAPI.openapi(app))  # builds and caches app.openapi_schema
        return app.openapi_schema

    return openapi
