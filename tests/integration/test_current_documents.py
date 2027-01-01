"""Which document is current: when each last changed (content_date), and the
documents that replace it (``replaces`` metadata -> ``replaced_by``)."""
import io
from datetime import datetime

import anyio
import pytest
from sqlalchemy import event, text

import export_samples as samples
from mcp_client import mcp_client
from models.DocumentModel import DocumentModel

pytestmark = pytest.mark.integration


@pytest.fixture
def pid(api):
    return api.create_project("policies")["project_id"]


def add(api, pid, name, replaces=None, **options):
    """A document about the travel budget, known by its name."""
    metadata = {} if replaces is None else {"replaces": replaces}
    metadata.update(options.pop("metadata", {}))
    item = {"text": f"The travel budget, as {name} has it.", "external_id": name,
            "file_name": f"{name}.txt", **options}
    if metadata:
        item["metadata"] = metadata
    response = api.client.post(f"/api/v1/projects/{pid}/documents/text", json={"items": [item]})
    assert response.status_code == 200, response.text
    return response.json()["results"][0]["document"]["document_id"]


def listed(api, pid, **params):
    """{external_id: [the names of what replaces it]}, as listed."""
    return {d["external_id"]: [r["file_name"][:-4] for r in d["replaced_by"]]
            for d in api.documents(pid, **params)["documents"]}


def get(api, pid, document_id, **params):
    response = api.client.get(f"/api/v1/projects/{pid}/documents/{document_id}", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def test_replaced_by_everywhere(api, pid):
    old = add(api, pid, "2025", metadata={"date": "2025-01-10"})
    new = add(api, pid, "2026", "2025", metadata={"date": "2026-01-12"})
    entry = {"document_id": new, "file_name": "2026.txt", "content_date": "2026-01-12T00:00:00Z"}

    assert get(api, pid, old)["replaced_by"] == [entry]
    assert get(api, pid, old)["content_date"] == "2025-01-10T00:00:00Z"
    assert get(api, pid, new)["replaced_by"] == []
    assert listed(api, pid) == {"2025": ["2026"], "2026": []}
    found = {d["document_id"]: d for d in
             api.retrieve(pid, query="travel budget", top_k=5)["documents"]}
    assert found[old]["replaced_by"] == [entry] and found[new]["replaced_by"] == []
    assert found[new]["content_date"] == "2026-01-12T00:00:00Z"

    # Set and removed on a document that is there already.
    path = f"/api/v1/projects/{pid}/documents/{new}"
    api.client.patch(path, json={"metadata": {"replaces": None}}).raise_for_status()
    assert listed(api, pid) == {"2025": [], "2026": []}
    api.client.patch(path, json={"metadata": {"replaces": ["2025", "x"]}}).raise_for_status()
    assert listed(api, pid) == {"2025": ["2026"], "2026": []}


def test_chains_lists_and_cycles(api, pid):
    for name, replaces in (("a", None), ("b", "a"), ("c", ["b", "other"]), ("other", None),
                           ("split-1", "whole"), ("split-2", "whole"), ("whole", None),
                           ("self", "self"), ("x", "y"), ("y", "x"), ("before", None),
                           ("number", 7)):
        add(api, pid, name, replaces)
    assert listed(api, pid) == {
        "a": ["c"], "b": ["c"], "c": [], "other": ["c"],
        "whole": ["split-2", "split-1"], "split-1": [], "split-2": [],
        "self": [], "x": [], "y": [], "before": [], "number": []}
    # Out of a cycle there is still a current one.
    add(api, pid, "z", "y")
    assert listed(api, pid)["y"] == ["z"] and listed(api, pid)["x"] == ["z"]
    # Only in the same project.
    other = api.create_project("other")["project_id"]
    add(api, other, "a")
    assert listed(api, other) == {"a": []}


def test_versions_and_documents_not_ready(api, pid):
    old = add(api, pid, "old")
    first = add(api, pid, "new", "old")
    # A new version keeps the metadata, and is the one named.
    add(api, pid, "new", text="The travel budget, second version.")
    (current,) = get(api, pid, old)["replaced_by"]
    assert current["document_id"] != first
    assert current["document_id"] == max(
        d["document_id"] for d in api.documents(pid, external_id="new")["documents"])

    with api.env.engine.begin() as connection:
        connection.execute(text("UPDATE documents SET status = 'failed' WHERE external_id = "
                                "'new'"))
    assert listed(api, pid)["old"] == []


def test_a_hidden_replacement_is_not_revealed(api, pid):
    old = add(api, pid, "old")
    add(api, pid, "draft", "old", access={"users": ["ana"]})
    add(api, pid, "final", "draft")
    assert listed(api, pid)["old"] == ["final"]
    assert listed(api, pid, user="ana")["old"] == ["final"]
    # Bo sees "old" and "final", but not what links them.
    assert listed(api, pid, user="bo") == {"old": [], "final": []}
    assert get(api, pid, old, user="bo")["replaced_by"] == []
    for user, expected in (("ana", ["final.txt"]), ("bo", [])):
        body = api.retrieve(pid, query="travel budget", top_k=5, user={"id": user})
        (found,) = [d for d in body["documents"] if d["document_id"] == old]
        assert [r["file_name"] for r in found["replaced_by"]] == expected


def test_the_dates_of_files_and_records(api, pid):
    import docx
    document, buffer = docx.Document(), io.BytesIO()
    document.add_paragraph("The travel budget.")
    document.core_properties.modified = datetime(2025, 6, 7, 8, 9, 10)
    document.save(buffer)
    api.upload(pid, raw=[("budget.docx", buffer.getvalue()),
                         ("jira.csv", samples.JIRA_CSV.encode()), ("plain.txt", b"No date.")])
    dates = {d["external_id"]: d["content_date"] for d in api.documents(pid)["documents"]}
    assert dates["budget.docx"] == "2025-06-07T08:09:10Z"
    assert dates["jira/ENG-12"] == "2024-01-06T13:00:00Z"
    assert dates["plain.txt"] is None


def test_reload_reads_the_date_of_an_older_document(api, pid):
    import docx
    document, buffer = docx.Document(), io.BytesIO()
    document.add_paragraph("The travel budget.")
    document.core_properties.modified = datetime(2025, 6, 7, 8, 9, 10)
    document.save(buffer)
    document_id = api.upload_one(pid, raw=("budget.docx", buffer.getvalue()))["document_id"]
    # As if added before Pagelore read the dates of files.
    with api.env.engine.begin() as connection:
        connection.execute(text("UPDATE documents SET document_metadata = "
                                "document_metadata - 'modified'"))
    path = f"/api/v1/projects/{pid}/documents/{document_id}/process"
    for reload, expected in ((False, None), (True, "2025-06-07T08:09:10Z")):
        response = api.client.post(path, json={"reload": reload})
        assert response.status_code == 200, response.text
        assert response.json()["content_date"] == expected
        assert response.json()["replaced_by"] == []


def test_mcp(api, pid):
    old = add(api, pid, "2025", metadata={"date": "2025-01-10"})
    new = add(api, pid, "2026", "2025", metadata={"date": "2026-01-12"})
    entry = {"document_id": new, "file_name": "2026.txt", "content_date": "2026-01-12T00:00:00Z"}

    async def main():
        async with mcp_client(api.env.app, "http://localhost:8000") as client:
            await client.initialize()
            full = await client.call("search", {"query": "travel budget"})
            short = await client.call("search", {"query": "travel budget", "short": True})
            listing = await client.call("list_documents", {"project_id": pid})
            read = await client.call("read_document", {"project_id": pid, "document_id": old})
        for documents in (full["documents"], listing["documents"], [read]):
            by_id = {d["document_id"]: d for d in documents}
            assert by_id[old]["replaced_by"] == [entry]
            assert by_id[old]["content_date"] == "2025-01-10T00:00:00Z"
            assert "replaced_by" not in by_id.get(new, {})
        by_id = {r["document_id"]: r for r in short["results"]}
        assert by_id[old]["replaced_by"] == [new]
        assert by_id[new]["content_date"] == "2026-01-12T00:00:00Z"
        assert "replaced_by" not in by_id[new]

    anyio.run(main)


def test_the_lookup_uses_the_index(api, pid):
    with api.env.engine.begin() as connection:
        connection.execute(text(
            "INSERT INTO documents (project_id, file_name, file_size, file_hash, external_id, "
            "status, user_metadata) SELECT :pid, 'f' || i, 1, 'h' || i, 'e' || i, 'indexed', "
            "jsonb_build_object('team', i % 7, 'replaces', 'e' || (i - 1)) "
            "FROM generate_series(1, 5000) i"), {"pid": pid})
        connection.execute(text("ANALYZE documents"))
    sessions = api.env.app.state.db_client
    model, plans = DocumentModel(sessions), []
    documents, _ = model.list_documents(pid, 1, 5)

    def explain(connection, cursor, statement, parameters, context, executemany):
        if "@>" in statement:
            with connection.connection.cursor() as other:
                other.execute(f"EXPLAIN {statement}", parameters)
                plans.append("\n".join(row[0] for row in other.fetchall()))

    engine = sessions.kw["bind"]
    event.listen(engine, "before_cursor_execute", explain)
    try:
        model.replaced_by(documents)
    finally:
        event.remove(engine, "before_cursor_execute", explain)
    assert plans and all("ix_documents_user_metadata" in plan for plan in plans), plans
