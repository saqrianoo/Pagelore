"""Typed records of emails, chats and tickets, and the exports they come from."""
import io
import json
import zipfile
from datetime import datetime
from types import SimpleNamespace

import pytest

import export_samples as samples
from stores.chunking.ChunkerFactory import contextual_text
from stores.chunking.ChunkerInterface import Chunk
from stores.loaders.LoaderInterface import LoaderError
from stores.loaders.exports import SlackExport, open_export
from stores.loaders.providers.EmailLoader import EmailLoader, outlook_fields
from stores.loaders.providers.JSONLoader import JSONLoader
from stores.loaders.records import (addresses, is_record, record_fields, record_metadata,
                                    record_sections, utc_date)


@pytest.fixture
def write(tmp_path):
    def write(name, content):
        path = tmp_path / name
        if not isinstance(content, (str, bytes)):
            content = json.dumps(content)
        path.write_bytes(content if isinstance(content, bytes) else content.encode())
        return str(path)
    return write


@pytest.mark.parametrize("value, expected", [
    ("2024-01-05", "2024-01-05T00:00:00Z"),
    ("2024-01-05T09:12:00.123+0100", "2024-01-05T08:12:00Z"),
    ("2024-01-05T09:12:00Z", "2024-01-05T09:12:00Z"),
    ("2024-01-05 09:12", "2024-01-05T09:12:00Z"),
    ("Fri, 5 Jan 2024 09:12:00 +0200", "2024-01-05T07:12:00Z"),
    ("05/Jan/24 1:12 PM", "2024-01-05T13:12:00Z"),
    ("Fri Jan 05 2024 09:12:00 GMT+0000 (GMT)", "2024-01-05T09:12:00Z"),
    (1704445920.0001, "2024-01-05T09:12:00Z"),
    (datetime(2024, 1, 5), "2024-01-05T00:00:00Z"),
    # Not read rather than guessed.
    ("01/02/2024", None), ("2024-02-31", None), ("next week", None), ("", None),
    (None, None), (True, None), (float("nan"), None), (1e30, None), ({}, None)])
def test_utc_date(value, expected):
    assert utc_date(value) == expected


def test_record_fields_are_cleaned():
    assert record_fields({"record_type": "email", "sender": ["a", "a"], "labels": "x",
                          "status": " In \n progress ", "date": "soon", "priority": None,
                          "assignee": {"name": "Bob"}, "other": 1, "participants": []}) == {
        "record_type": "email", "sender": "a", "labels": ["x"], "status": "In progress"}
    assert record_fields({"sender": ["a", "b"]}) == {"sender": ["a", "b"]}
    assert addresses("Ann Lee <Ann@X.com>, bob@x.com", None, "Zed", "ann@x.com") == \
        ["ann@x.com", "bob@x.com", "Zed"]


@pytest.mark.parametrize("data, expected", [
    ({"record_type": "chat", "messages": [{"text": "hi"}]}, True),
    ({"record_type": "chat", "text": "hi"}, True),
    ({"record_type": "ticket", "title": "Only a title"}, True),
    ({"record_type": "chat", "title": "Only a title"}, False),
    ({"record_type": "song", "text": "la"}, False),
    ({"record_type": ["chat"], "text": "la"}, False),
    ({"record_type": "chat", "messages": ["hi"]}, False),
    ({"record_type": "chat", "messages": [{"text": 1}]}, False),
    ({"text": "hi"}, False), ([], False), (None, False)])
def test_is_record(data, expected):
    assert is_record(data) is expected


def test_json_loader_reads_records(write):
    path = write("a.json", {
        "record_type": "chat", "record_id": "eng/1", "channel": "eng", "title": "Deploy",
        "messages": [{"sender": "Ann", "date": "2024-01-05T09:12:00Z", "text": "Failed\x00."},
                     {"sender": "Bob", "date": "2024-01-06", "text": "Fixed.",
                      "attachments": ["a.log"]}, {"text": ""}]})
    loaded = JSONLoader().load(path, "a.json")
    assert [s.text for s in loaded.sections] == [
        "#eng\n\nAnn (2024-01-05 09:12): Failed.",
        "Bob (2024-01-06 00:00): Fixed.\n[Files: a.log]"]
    assert (loaded.loader, loaded.content_type, loaded.page_unit) == ("RECORD", "text", "message")
    assert loaded.metadata == {
        "title": "Deploy", "author": "Ann", "message_count": 3, "attachments": ["a.log"],
        "record_type": "chat", "record_id": "eng/1", "channel": "eng", "sender": ["Ann", "Bob"],
        "participants": ["Ann", "Bob"], "date": "2024-01-05T09:12:00Z",
        "last_date": "2024-01-06T00:00:00Z"}
    chunk = Chunk(text="Fixed.", char_start=0, char_end=6)
    assert "channel: eng\ndate: 2024-01-05T09:12:00Z\n" in \
        contextual_text(chunk, "a.json", loaded.metadata)
    # The same names in other files mean something else.
    assert "channel" not in contextual_text(chunk, "a.json", {"channel": "eng"})

    with pytest.raises(LoaderError, match="no text"):
        JSONLoader().load(write("b.json", {"record_type": "chat", "messages": [{"text": " "}]}),
                          "b.json")
    # One issue as an API returns it.
    ticket = JSONLoader().load(write("c.json", samples.JIRA_ISSUE), "c.json")
    assert ticket.metadata["record_id"] == "ENG-5" and ticket.metadata["parent"] == "ENG-1"
    # Any other JSON is read as before.
    assert JSONLoader().load(write("d.json", {"record_type": "x", "text": "y"}),
                             "d.json").content_type == "json"


def test_email_fields(write):
    loaded = EmailLoader().load(write("a.eml", samples.EML), "a.eml")
    assert loaded.metadata == {
        "title": "Re: Deploy", "author": "Bob <Bob@Example.com>", "message_count": 1,
        "record_type": "email", "record_id": "2@x", "thread": "0@x", "parent": "1@x",
        "sender": "bob@example.com", "participants": ["bob@example.com", "ann@example.com"],
        "date": "2024-01-05T10:12:00Z", "last_date": "2024-01-05T10:12:00Z"}
    # A mailbox kept whole has everyone, and no single id.
    whole = EmailLoader().load(write("a.mbox", samples.MBOX), "a.mbox").metadata
    assert whole["sender"] == ["ann@example.com", "zed@example.com", "bob@example.com"]
    assert (whole["date"], whole["last_date"]) == ("2024-01-05T09:12:00Z", "2024-01-05T10:12:00Z")
    assert not {"record_id", "thread", "parent"} & set(whole)
    # Without headers there is only the type.
    bare = EmailLoader().load(write("b.eml", "\nJust text.\n"), "b.eml").metadata
    assert bare == {"message_count": 1, "record_type": "email"}


def test_outlook_fields():
    # A draft or an internal message has no internet headers.
    message = SimpleNamespace(header={}, sender="Ann Lee <Ann@x.com>", to="Bob <bob@x.com>; Cy",
                              cc=None, date=datetime(2024, 1, 5), messageId="<5@x>",
                              inReplyTo="<4@x>")
    assert outlook_fields(message) == {
        "record_type": "email", "record_id": "5@x", "parent": "4@x", "thread": "4@x",
        "sender": "ann@x.com", "participants": ["ann@x.com", "bob@x.com", "Cy"],
        "date": "2024-01-05T00:00:00Z", "last_date": "2024-01-05T00:00:00Z"}
    assert outlook_fields(SimpleNamespace()) == {"record_type": "email"}


def test_mailbox_conversations(write):
    deploy, old = open_export(write("a.mbox", samples.MBOX), "a.mbox")
    assert (deploy.file_name, deploy.external_id) == ("2024-01-05 Deploy plan.json", "mail/1@x")
    assert record_metadata(deploy.record)["title"] == "Deploy / plan"
    # Both messages, once each, and not the third copy.
    assert [s.text.rsplit("\n\n", 1)[1] for s in record_sections(deploy.record)] == \
        ["The deploy is on Monday.", "Tuesday is better."]
    fields = record_metadata(deploy.record)
    assert fields["sender"] == ["ann@example.com", "bob@example.com"]
    assert fields["thread"] == "1@x" and "parent" not in fields
    # Its first messages are elsewhere: named by its own (made up) id.
    assert old.record["thread"] == "0@x" and old.record["parent"] == "9@x"
    assert old.external_id == "mail/" + old.record["record_id"]
    assert len(old.record["record_id"]) == 32
    assert list(open_export(write("b.mbox", ""), "b.mbox")) == []


def slack(files=None, **options):
    archive = zipfile.ZipFile(io.BytesIO(samples.slack_zip(files, **options)))
    return SlackExport.find(archive, max_file_size=10**6)


def test_slack_export():
    found = {d.external_id: d for d in slack().documents()}
    assert set(found) == {"slack/T1/eng/1704445920.000100", "slack/T1/eng/1704532330.0",
                          "slack/T1/eng/2024-01-05", "slack/T1/D1/2024-01-06"}
    thread = found["slack/T1/eng/1704445920.000100"]
    # From two days, with names for ids.
    assert [s.text for s in record_sections(thread.record)] == [
        "#eng\n\nAnn Lee (2024-01-05 09:12): Deploy failed, @Bob & @here: "
        "log (https://ci.example.com/1) #eng",
        "Bob (2024-01-06 09:12): Rolled back.\n[Files: rollback.log]"]
    assert thread.file_name.startswith("eng/2024-01-05 Deploy failed")
    assert thread.file_name.count("/") == 1
    fields = record_metadata(thread.record)
    assert fields["record_id"] == fields["thread"] == "eng/1704445920.000100"
    assert fields["channel"] == "eng" and "parent" not in fields

    # A reply whose thread is in an older export points to it.
    late = found["slack/T1/eng/1704532330.0"].record
    assert late["parent"] == late["thread"] == "eng/1604445920.000100"

    day = record_sections(found["slack/T1/eng/2024-01-05"].record)
    assert [s.text.split(": ", 1)[1] for s in day] == [
        "Lunch at noon?", "Disk full\ndb-1", "Its replies were deleted."]
    assert "alerts (" in day[1].text
    assert found["slack/T1/D1/2024-01-06"].record["channel"] == "DM: Ann Lee, Bob"


def test_files_in_older_slack_exports():
    """One "file", and comments on it that name their writer elsewhere."""
    file = {"id": "F1", "name": "plan.pdf"}
    days = {"users.json": [{"id": "U064ABCDE", "real_name": "Ann Lee"},
                           {"id": "U064ABCDF", "real_name": "Bob"}],
            "channels.json": [{"id": "C1", "name": "eng"}],
            "eng/2016-01-05.json": [
                {"subtype": "file_share", "user": "U064ABCDE", "ts": "1451985120.0",
                 "file": file,
                 "text": "<@U064ABCDE|ann> uploaded a file: <https://x.example|Plan>"},
                {"subtype": "file_comment", "user": None, "ts": "1451985130.0", "file": file,
                 "comment": {"user": "U064ABCDF", "comment": "Nice"},
                 "text": "<@U064ABCDF> commented on U064ABCDE's file <https://x.example|Plan>: "
                         "Nice"}]}
    archive = zipfile.ZipFile(io.BytesIO(samples.slack_zip(days)))
    (day,) = SlackExport.find(archive, 10**6).documents()
    shared, comment = day.record["messages"]
    assert (shared["sender"], shared["attachments"]) == ("Ann Lee", ["plan.pdf"])
    assert (comment["sender"], comment["text"]) == \
        ("Bob", "@Bob commented on Ann Lee's file Plan (https://x.example): Nice")


def test_slack_access():
    def access(files):
        return {d.external_id.split("/")[2]: d.access and (d.access.public, d.access.users)
                for d in slack(files).documents()}
    ann, bob, cy = "ann@example.com", "bob@example.com", "cy@example.com"
    # Not the member who left Slack, nor the one without an address.
    assert access(samples.slack_with_private()) == {
        "eng": None, "D1": (False, (ann, bob)), "leads": (False, (ann, cy)),
        "flagged": (False, (bob,)), "unlisted": (False, ())}
    # Without addresses or a readable list of channels, nobody.
    assert access(samples.SLACK) == {"eng": None, "D1": (False, ())}
    assert access(samples.slack_with_private(**{"channels.json": None}))["eng"] == (False, ())
    # A name in both lists is private; a list can be too long for a document.
    both = [{"id": "G2", "name": "eng", "members": ["U2"]}]
    assert access(samples.slack_with_private(**{"groups.json": both}))["eng"] == (False, (bob,))
    many = [{"id": str(n), "team_id": "T1", "profile": {"email": f"u{n}@example.com"}}
            for n in range(1001)]
    group = [{"id": "G1", "name": "leads", "members": [u["id"] for u in many]}]
    assert access(samples.slack_with_private(
        **{"users.json": many, "groups.json": group}))["leads"] == (False, ())


def test_slack_export_is_recognized():
    assert slack(folder="").days.keys() == {"eng", "D1"}
    assert slack({"users.json": [], "eng/2024-01-05.json": []}) is None
    assert slack({"users.json": [], "channels.json": []}) is None
    assert slack({"channels.json": [], "eng/2024-01-05.json": []}) is None
    export = slack(extra={"notes.txt": "x", "Acme export/eng/readme.txt": "x"})
    assert not {"notes.txt", "Acme export/eng/readme.txt"} & export.members


def test_slack_export_with_broken_parts():
    files = {"users.json": {"not": "a list"}, "channels.json": None,
             "eng/2024-01-05.json": [None, {"ts": "x", "text": "a"}, {"text": "b"},
                                     {"ts": "1704445920.1", "text": "ok", "user": "U9",
                                      "files": [None], "attachments": "x"}],
             "eng/2024-01-06.json": {"a": 1}, "big/2024-01-05.json": ["x" * 2000]}
    archive = zipfile.ZipFile(io.BytesIO(samples.slack_zip(files)))
    big, day = SlackExport.find(archive, max_file_size=1000).documents()
    assert "FILE_MAX_SIZE_MB" in big.error and big.record is None
    assert day.external_id == "slack/eng/2024-01-05"
    assert [m["text"] for m in day.record["messages"]] == ["ok"]


def test_jira_csv(write):
    bug, epic = open_export(write("a.csv", samples.JIRA_CSV), "a.csv")
    assert (bug.external_id, bug.file_name) == ("jira/ENG-12", "ENG-12 Login fails.json")
    fields = record_metadata(bug.record)
    assert fields == {
        "title": "ENG-12: Login fails", "author": "Ann Lee", "message_count": 2,
        "attachments": [], "record_type": "ticket", "record_id": "ENG-12", "thread": "ENG-12",
        "parent": "ENG-1", "sender": "Ann Lee", "participants": ["Ann Lee", "Bob"],
        "date": "2024-01-05T09:12:00Z", "last_date": "2024-01-06T13:00:00Z", "status": "Done",
        "priority": "High", "assignee": "Bob", "labels": ["auth", "web"],
        "project": "Engineering", "ticket_type": "Bug", "resolution": "Duplicate",
        "components": ["web", "api"], "affects_versions": ["4.1"], "fix_versions": ["4.2"]}
    first, fixed, thanks = [s.text for s in record_sections(bug.record)]
    assert first.startswith("ENG-12: Login fails\nType: Bug\nStatus: Done\n"
                            "Resolution: Duplicate\n")
    assert "Components: web, api\nAffects versions: 4.1\nFix versions: 4.2\n" \
           "Environment: Linux\n" in first
    assert "Links: Blocks ENG-3" in first and first.endswith("Steps:\nopen the page")
    assert fixed == "Comment by Bob (2024-01-05 10:00):\nFixed; really"
    assert thanks.endswith("Thanks")
    assert record_metadata(epic.record)["status"] == "Open"
    # With ";" as Jira can write it.
    semicolons = "Issue key;Summary;Status\nENG-1;One, two;Open\n"
    assert [t.record["title"] for t in open_export(write("b.csv", semicolons), "b.csv")] == \
        ["One, two"]


def test_linear_csv(write):
    (issue,) = open_export(write("a.csv", samples.LINEAR_CSV), "a.csv")
    assert issue.external_id == "linear/OPS-7"
    fields = record_metadata(issue.record)
    assert fields["date"] == "2024-01-05T09:12:00Z" and fields["parent"] == "OPS-1"
    assert fields["labels"] == ["security", "infra"] and fields["project"] == "Ops"
    assert "priority" not in fields


def test_json_tickets(write):
    (issue,) = open_export(write("a.json", {"issues": [samples.JIRA_ISSUE]}), "a.json")
    assert issue.source_uri == "https://acme.atlassian.net/browse/ENG-5"
    first, comment = [s.text for s in record_sections(issue.record)]
    assert "Resolution: Fixed" in first and "Environment" not in first
    assert "Components: search\nAffects versions: 4.1\nFix versions: 4.2\n" in first
    assert first.endswith("Links: is blocked by ENG-3\n\n"
                          "Ask @Bob\ndocs (https://d.example.com)\n\n- one\n\na | b")
    assert comment == "Comment by Bob (2024-01-06 09:12):\nLooking."

    crash, fix = open_export(write("b.json", samples.GITHUB_ISSUES), "b.json")
    assert (crash.external_id, crash.source_uri) == \
        ("github/acme/app/3", "https://github.com/acme/app/issues/3")
    assert (crash.record["status"], crash.record["assignee"]) == ("open", "bob")
    assert crash.record["messages"][0]["sender"] == "bob"
    assert fix.record["ticket_type"] == "pull request" and "text" not in fix.record

    (backups,) = open_export(write("c.json", samples.LINEAR_ISSUES), "c.json")
    assert (backups.record["priority"], backups.record["parent"]) == ("High", "OPS-7")


@pytest.mark.parametrize("name, content", [
    ("a.csv", "name,age\nAnn,30\n"), ("a.csv", ""),
    # The right columns, but not tickets.
    ("a.csv", "Issue key,Summary,Status\nJanuary,Sales,Up\n"),
    ("a.csv", "Issue key,Summary,Status\n"),
    ("a.json", "{not json"), ("a.json", {"fields": 1}), ("a.json", []),
    ("a.json", [{"number": 1, "title": "Row", "state": "NY"}]),
    ("a.json", [samples.JIRA_ISSUE, {"key": "x", "fields": {}}]),
    # One ticket is read by the JSON loader.
    ("a.json", samples.JIRA_ISSUE),
    ("a.txt", samples.MBOX), ("a.eml", samples.EML)])
def test_other_files_are_not_exports(write, name, content):
    assert open_export(write(name, content), name) is None
