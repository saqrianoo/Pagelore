"""The /docs page shows file pickers for uploads."""
from utils.openapi import _mark_file_fields


def _file_fields(schema):
    found = []

    def walk(node):
        if isinstance(node, dict):
            if node.get("contentMediaType") == "application/octet-stream":
                found.append(node)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(schema)
    return found


def test_upload_fields_are_binary():
    import main

    schema = main.app.openapi()
    fields = _file_fields(schema)
    assert len(fields) >= 2  # the multi-file upload and the preview file
    assert all(field["format"] == "binary" for field in fields)
    upload = schema["components"]["schemas"][
        "Body_upload_documents_api_v1_projects__project_id__documents_post"]
    assert upload["properties"]["files"]["items"]["format"] == "binary"
    assert main.app.openapi() is schema  # built once


def test_mark_file_fields_leaves_other_strings():
    schema = {"a": {"type": "string"},
              "b": [{"type": "string", "contentMediaType": "application/octet-stream"}],
              "c": {"type": "string", "contentMediaType": "image/png", "format": "x"}}
    _mark_file_fields(schema)
    assert schema["a"] == {"type": "string"}
    assert schema["b"][0]["format"] == "binary"
    assert schema["c"]["format"] == "x"
