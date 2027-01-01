"""Emails, chats and tickets: one document each, filtered by typed fields."""
import json
from pathlib import Path

import anyio
import pytest
from sqlalchemy import text

import export_samples as samples
from mcp_client import mcp_client

pytestmark = pytest.mark.integration


@pytest.fixture
def pid(api):
    return api.create_project("work")["project_id"]


@pytest.fixture
def corpus(api, pid):
    body = api.upload(pid, raw=[
        ("slack.zip", samples.slack_zip(extra={"notes.txt": "Plain notes."})),
        ("inbox.mbox", samples.MBOX.encode()), ("jira.csv", samples.JIRA_CSV.encode()),
        ("plain.txt", b"No metadata here.")])
    assert body["counts"] == {"indexed": 4 + 1 + 2 + 2 + 1}, body
    return pid


def keys(api, pid, metadata=None, **params):
    if metadata is not None:
        params["metadata"] = json.dumps(metadata)
    return {d["external_id"] for d in api.documents(pid, **params)["documents"]}


def groups(api, pid, by, **params):
    response = api.client.get(f"/api/v1/projects/{pid}/documents/counts",
                              params={"by": by, **params})
    assert response.status_code == 200, response.text
    return {g["value"]: g["documents"] for g in response.json()["groups"]}


def set_metadata(api, pid, external_id, metadata):
    with api.env.engine.begin() as connection:
        assert connection.execute(
            text("UPDATE documents SET user_metadata = CAST(:m AS jsonb) "
                 "WHERE project_id = :pid AND external_id = :key"),
            {"m": json.dumps(metadata), "pid": pid, "key": external_id}).rowcount == 1


def test_filters(api, corpus):
    pid = corpus
    thread = "slack/T1/eng/1704445920.000100"
    assert keys(api, pid, {"record_type": "ticket"}) == {"jira/ENG-12", "jira/ENG-1"}
    assert keys(api, pid, {"record_type": "ticket", "status": "Open"}) == {"jira/ENG-1"}
    assert keys(api, pid, {"parent": "ENG-1"}) == {"jira/ENG-12"}
    assert keys(api, pid, {"labels": "auth"}) == {"jira/ENG-12"}
    assert keys(api, pid, {"channel": "eng", "sender": "Bob"}) == \
        {thread, "slack/T1/eng/2024-01-05"}
    assert keys(api, pid, {"sender": {"$in": ["bob@example.com", "nobody"]}}) == {"mail/1@x"}
    assert keys(api, pid, {"thread": "1@x"}) == {"mail/1@x"}
    # From the first message's date to the last one's.
    assert keys(api, pid, {"channel": "eng", "date": {"$lt": "2024-01-06"},
                           "last_date": {"$gte": "2024-01-06"}}) == {thread}
    assert keys(api, pid, folder="slack/T1/D1") == {"slack/T1/D1/2024-01-06"}

    # Documents without the field, or without any metadata, match "not".
    others = keys(api, pid) - {"jira/ENG-12"}
    assert "plain.txt" in others
    for metadata in ({"status": {"$ne": "Done"}}, {"status": {"$nin": ["Done", "x"]}},
                     {"$not": {"status": "Done"}}, {"$not": {"status": {"$gte": "Done",
                                                                        "$lt": "E"}}}):
        assert keys(api, pid, metadata) == others, metadata
    assert keys(api, pid, {"status": {"$exists": True}}) == {"jira/ENG-12", "jira/ENG-1"}
    assert keys(api, pid, {"record_type": {"$exists": False}}) == \
        {"plain.txt", "slack.zip/notes.txt"}

    # In search too.
    found = api.retrieve(pid, query="deploy", filters={"metadata": {"record_type": "email"}})
    assert {d["document_metadata"]["record_type"] for d in found["documents"]} == {"email"}
    assert found["documents"][0]["metadata"] == {}


def test_the_users_metadata_wins(api, corpus):
    pid = corpus
    set_metadata(api, pid, "jira/ENG-12", {"status": "Shipped", "team": "web"})
    set_metadata(api, pid, "jira/ENG-1", {"priority": None})
    set_metadata(api, pid, "plain.txt", {"status": "Open"})
    assert keys(api, pid, {"status": "Done"}) == set()
    assert keys(api, pid, {"status": "Shipped"}) == {"jira/ENG-12"}
    assert keys(api, pid, {"status": "Open"}) == {"jira/ENG-1", "plain.txt"}
    assert keys(api, pid, {"status": {"$gte": "S"}}) == {"jira/ENG-12"}
    assert keys(api, pid, {"priority": "Low"}) == set()
    assert groups(api, pid, "metadata.status", metadata='{"status": {"$exists": true}}') == \
        {"Open": 2, "Shipped": 1}


def test_counts(api, corpus):
    pid = corpus
    assert groups(api, pid, "metadata.record_type") == {"chat": 4, "email": 2, "ticket": 2,
                                                        None: 2}
    assert groups(api, pid, "metadata.channel", metadata='{"record_type": "chat"}') == \
        {"eng": 3, "DM: Ann Lee, Bob": 1}
    assert groups(api, pid, "metadata.labels", metadata='{"record_id": "ENG-12"}') == \
        {"auth": 1, "web": 1}
    set_metadata(api, pid, "jira/ENG-12", {"status": "Shipped", "team": "web"})
    used = groups(api, pid, "metadata")
    # A key that is in both is counted once; the loader's others are not keys.
    assert (used["status"], used["team"], used["record_type"]) == (2, 1, 8)
    assert not {"title", "author", "message_count"} & set(used)


def test_only_records_have_typed_fields(api, pid):
    document = api.upload_one(pid, raw=("a.txt", b"Some text."))
    with api.env.engine.begin() as connection:
        connection.execute(text("UPDATE documents SET document_metadata = "
                                "'{\"date\": \"2024\", \"status\": \"x\"}' "
                                "WHERE document_id = :id"), {"id": document["document_id"]})
    assert keys(api, pid, {"status": "x"}) == set()
    assert keys(api, pid, {"status": {"$exists": True}}) == set()
    assert groups(api, pid, "metadata") == {}
    assert groups(api, pid, "metadata.status") == {None: 1}


def test_a_newer_export_replaces_what_changed(api, pid):
    api.upload(pid, raw=[("jira.csv", samples.JIRA_CSV.encode())], external_id="acme",
               metadata='{"team": "web"}')
    assert keys(api, pid) == {"acme/jira/ENG-12", "acme/jira/ENG-1"}
    newer = samples.JIRA_CSV.replace(",Epic,Open,", ",Epic,Done,")
    body = api.upload(pid, raw=[("jira-2.csv", newer.encode())], external_id="acme")
    assert body["counts"] == {"duplicate": 1, "indexed": 1}
    assert keys(api, pid, {"status": "Done", "team": "web"}) == \
        {"acme/jira/ENG-12", "acme/jira/ENG-1"}
    assert keys(api, pid, {"status": "Open"}) == set()


def test_limits(api, pid, monkeypatch):
    monkeypatch.setenv("EXPORT_MAX_DOCUMENTS", "1")
    body = api.upload(pid, raw=[("jira.csv", samples.JIRA_CSV.encode())], process=False)
    assert body["counts"] == {"created": 1, "rejected": 1}
    assert body["results"][1]["message"].startswith("1 more conversations or tickets")

    monkeypatch.setenv("ARCHIVE_MAX_TOTAL_SIZE_MB", "0")
    body = api.upload(pid, raw=[("slack.zip", samples.slack_zip())], process=False)
    assert body["counts"] == {"rejected": 1}
    assert "ARCHIVE_MAX_TOTAL_SIZE_MB" in body["results"][0]["message"]


def test_private_slack_conversations(api, pid):
    ann, bob, cy = "ann@example.com", "bob@example.com", "cy@example.com"

    def channels(user=None, **identity):
        identity = {"user": user, **identity} if user else identity
        found = api.documents(pid, **identity)["documents"]
        return {d["external_id"].split("/")[2] for d in found}

    def upload(files, **form):
        return api.upload(pid, raw=[("slack.zip", samples.slack_zip(files))], **form)

    # The upload's access is for the public channels only.
    body = upload(samples.slack_with_private(), access=json.dumps({"groups": ["staff"]}))
    leads = next(r["document"] for r in body["results"] if "leads/" in r["file_name"])
    assert leads["access"] == {"public": False, "users": [ann, cy], "groups": []}
    assert channels(ann) == {"D1", "leads"}
    assert channels(bob, groups="staff") == {"eng", "D1", "flagged"}
    assert channels("zoe@example.com") == set()
    assert channels() == {"eng", "D1", "leads", "flagged", "unlisted"}

    # Search follows it, in every mode.
    for mode in ("vector", "keyword", "hybrid"):
        found = {user: {r["file_name"].split("/")[1] for r in api.retrieve(
                    pid, query="budget leads", top_k=20, mode=mode,
                    user={"id": user})["results"]} for user in (bob, cy)}
        assert "leads" in found[cy] and not found[bob] & {"leads", "unlisted"}, (mode, found)

    # Bob joins and Cy leaves: also for the messages that have not changed.
    body = upload(samples.slack_with_private(leads=["U1", "U2"]))
    assert body["counts"] == {"duplicate": 7}
    leads = next(r["document"] for r in body["results"] if "leads/" in r["file_name"])
    assert leads["access"]["users"] == [ann, bob]
    assert channels(cy) == set() and "leads" in channels(bob)
    assert "eng" in channels(bob, groups="staff") and "eng" not in channels(bob)


def test_without_splitting(api, pid, monkeypatch):
    monkeypatch.setenv("SPLIT_EXPORTS", "false")
    body = api.upload(pid, raw=[("inbox.mbox", samples.MBOX.encode()),
                                ("jira.csv", samples.JIRA_CSV.encode())])
    assert [r["document"]["external_id"] for r in body["results"]] == ["inbox.mbox", "jira.csv"]
    assert keys(api, pid, {"sender": "zed@example.com"}) == {"inbox.mbox"}


def test_in_the_background(api, pid, monkeypatch):
    monkeypatch.setenv("FILE_KEEP_ORIGINALS", "false")
    body = api.upload(pid, raw=[("jira.csv", samples.JIRA_CSV.encode())], background=True)
    job = api.run_job(pid, body["job_id"])
    assert job["result"]["counts"] == {"indexed": 2}, job
    assert keys(api, pid, {"status": "Open"}) == {"jira/ENG-1"}


def test_the_index_is_used(api, corpus):
    from sqlalchemy.dialects import postgresql
    from models.metadata_filter import metadata_filter_condition
    condition = metadata_filter_condition({"record_id": "ENG-12"}).compile(
        dialect=postgresql.dialect(), compile_kwargs={"render_postcompile": True})
    with api.env.engine.begin() as connection:
        connection.exec_driver_sql("SET LOCAL enable_seqscan = off")
        plan = "\n".join(row[0] for row in connection.exec_driver_sql(
            f"EXPLAIN SELECT 1 FROM documents WHERE {condition}",
            condition_parameters(condition)))
    assert "ix_documents_record_fields" in plan and "ix_documents_user_metadata" in plan, plan


def condition_parameters(condition):
    processors = condition._bind_processors
    return {k: processors[k](v) if k in processors else v
            for k, v in condition.params.items()}


def test_records_from_an_app(api, pid):
    record = {"record_type": "chat", "record_id": "ops/2", "thread": "ops/1", "parent": "ops/1",
              "channel": "ops", "messages": [{"sender": "Ann", "date": "2024-01-05",
                                              "text": "All good\u0000."}]}
    response = api.client.post(f"/api/v1/projects/{pid}/documents/text", json={"items": [
        {"json": record, "external_id": "chat-2"},
        {"json": samples.JIRA_ISSUE, "external_id": "issue"},
        {"text": "Typed by hand.", "external_id": "own",
         "metadata": {"record_type": "chat", "channel": "ops"}}]})
    assert response.status_code == 200, response.text
    assert response.json()["counts"] == {"indexed": 3}, response.text
    assert keys(api, pid, {"parent": "ops/1"}) == {"chat-2"}
    assert keys(api, pid, {"channel": "ops"}) == {"chat-2", "own"}
    assert keys(api, pid, {"record_id": "ENG-5"}) == {"issue"}


def test_mcp(api, corpus):
    async def main():
        async with mcp_client(api.env.app, "http://localhost:8000") as client:
            await client.initialize()
            listed = await client.call("list_documents", {
                "project_id": corpus, "metadata": {"record_id": "ENG-12"}})
            (document,) = listed["documents"]
            # Without what repeats: the thread is the ticket itself, and
            # last_date is the document's date.
            assert document["content_date"] == "2024-01-06T13:00:00Z"
            assert document["metadata"] == {
                "record_type": "ticket", "record_id": "ENG-12", "parent": "ENG-1",
                "sender": "Ann Lee", "date": "2024-01-05T09:12:00Z",
                "status": "Done", "priority": "High",
                "assignee": "Bob", "labels": ["auth", "web"], "project": "Engineering",
                "ticket_type": "Bug", "resolution": "Duplicate", "components": ["web", "api"],
                "affects_versions": ["4.1"], "fix_versions": ["4.2"]}
            found = await client.call("search", {
                "query": "deploy", "project_ids": [corpus], "metadata": {"channel": "eng"}})
            assert found["results"]
            assert {d["metadata"]["channel"] for d in found["documents"]} == {"eng"}
            read = await client.call("read_document", {
                "project_id": corpus, "document_id": document["document_id"]})
            assert read["text"].startswith("## Message 1\n\nENG-12: Login fails")
    anyio.run(main)


def test_nul_characters(api, pid):
    """Postgres refuses them in text and JSONB."""
    record = {"record_type": "chat", "record_id": "a\0b", "channel": "e\0ng", "title": "T\0",
              "messages": [{"sender": "A\0nn", "text": "Hello\0 there"}]}
    mail = samples.MBOX.replace("1@x", "1\0@x").replace("Subject: ", "Subject: \0")
    body = api.upload(pid, raw=[("r.json", json.dumps(record).encode()),
                                ("inbox.mbox", mail.encode())])
    assert set(body["counts"]) == {"indexed"}, body
    assert keys(api, pid, {"channel": "eng", "record_id": "ab"}) == {"r.json"}
    assert len(keys(api, pid, {"record_type": "email"})) == body["counts"]["indexed"] - 1


def test_the_example_in_the_docs(api, pid):
    page = (Path(__file__).parents[2] / "docs/ingestion/records.md").read_text("utf-8")
    body = json.loads(page.split("documents/text -H 'Content-Type: application/json' \\\n"
                                 "     -d '")[1].split("'\n```")[0])
    response = api.client.post(f"/api/v1/projects/{pid}/documents/text", json=body)
    assert response.json()["counts"] == {"indexed": 1}, response.text
    assert keys(api, pid, {"channel": "eng", "sender": "Bob",
                           "last_date": "2024-01-05T09:15:00Z"}) == {"teams/eng/991"}
