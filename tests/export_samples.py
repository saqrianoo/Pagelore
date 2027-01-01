"""Made-up exports of chats, emails and tickets."""
import io
import json
import zipfile

MBOX = """From a Mon Jan  1 00:00:00 2024
From: Ann Lee <Ann@Example.com>
To: bob@example.com, "Lee, Cy" <cy@example.com>
Date: Fri, 5 Jan 2024 09:12:00 +0000
Subject: Deploy / plan
Message-ID: <1@x>

The deploy is on Monday.

From b Mon Jan  1 00:00:00 2024
From: Zed <zed@example.com>
Subject: Re: Old topic
References: <0@x> <9@x>

An answer to a message that is not here.

From c Mon Jan  1 00:00:00 2024
From: Bob <bob@example.com>
To: ann@example.com
Date: Fri, 5 Jan 2024 11:12:00 +0100
Subject: Re: Deploy / plan
Message-ID: <2@x>
In-Reply-To: <1@x>
References: <1@x>

Tuesday is better.

From b Mon Jan  1 00:00:00 2024
From: Bob <bob@example.com>
Date: Fri, 5 Jan 2024 11:12:00 +0100
Subject: Re: Deploy / plan
Message-ID: <2@x>
In-Reply-To: <1@x>

Tuesday is better.
"""

EML = """From: Bob <Bob@Example.com>
To: ann@example.com
Date: Fri, 5 Jan 2024 11:12:00 +0100
Subject: Re: Deploy
Message-ID: <2@x>
In-Reply-To: <1@x>
References: <0@x> <1@x>

Tuesday is better.
"""

SLACK = {
    "users.json": [{"id": "U1", "team_id": "T1", "name": "ann", "real_name": "Ann Lee"},
                   {"id": "U2", "team_id": "T1", "name": "bob", "profile": {"real_name": "Bob"}}],
    "channels.json": [{"id": "C1", "name": "eng"}],
    "dms.json": [{"id": "D1", "members": ["U1", "U2"]}],
    "integration_logs.json": [{"service": "secret"}],
    "eng/2024-01-05.json": [
        {"user": "U1", "ts": "1704445920.000100", "thread_ts": "1704445920.000100",
         "text": "Deploy failed, <@U2> &amp; <!here>: <https://ci.example.com/1|log> <#C1>"},
        {"subtype": "channel_join", "user": "U1", "ts": "1704445921.0", "text": "joined"},
        {"user": "U2", "ts": "1704445925.000200", "text": "Lunch at noon?"},
        {"bot_id": "B1", "username": "alerts", "ts": "1704445926.0", "text": "",
         "attachments": [{"title": "Disk full", "text": "db-1", "fallback": "x"}]},
        {"user": "U1", "ts": "1704445927.0", "thread_ts": "1704445927.0", "reply_count": 1,
         "text": "Its replies were deleted."}],
    "eng/2024-01-06.json": [
        {"user": "U2", "ts": "1704532320.000100", "thread_ts": "1704445920.000100",
         "text": "Rolled back.", "files": [{"name": "rollback.log"}]},
        {"user": "U1", "ts": "1704532330.0", "thread_ts": "1604445920.000100",
         "text": "An answer to an older thread."}],
    "D1/2024-01-06.json": [{"user": "U1", "ts": "1704532330.0", "text": "Hi Bob"}],
}

def slack_with_private(leads=("U1", "U3", "U4", "U5"), **files) -> dict:
    """SLACK with email addresses, a private channel and other conversations
    that are not public."""
    def user(key, email, **more):
        return {"id": key, "team_id": "T1", "name": key, "profile": {"email": email}, **more}

    def day(text):
        return [{"user": "U1", "ts": "1704532330.0", "text": text}]
    return {**SLACK, "users.json": [
                user("U1", "Ann@Example.com"), user("U2", "bob@example.com"),
                user("U3", "left@example.com", deleted=True), user("U4", None),
                user("U5", "cy@example.com")],
            "channels.json": [{"id": "C1", "name": "eng"},
                              {"id": "C2", "name": "flagged", "is_private": True,
                               "members": ["U2"]}],
            "groups.json": [{"id": "G1", "name": "leads", "members": list(leads)}],
            "leads/2024-01-06.json": day("The budget of the leads"),
            "flagged/2024-01-06.json": day("The budget of Bob"),
            "unlisted/2024-01-06.json": day("The budget of nobody"), **files}


JIRA_CSV = '''Summary,Issue key,Issue id,Issue Type,Status,Project name,Priority,Assignee,\
Assignee Id,Reporter,Reporter Id,Created,Updated,Labels,Labels,Description,Parent,Comment,\
Comment,Outward issue link (Blocks),Resolution,Component/s,Component/s,Fix Version/s,\
Affects Version/s,Environment
Login fails,ENG-12,100,Bug,Done,Engineering,High,Bob,b1,Ann Lee,a1,05/Jan/24 9:12 AM,\
06/Jan/24 1:00 PM,auth,web,"Steps:
open the page",101,"05/Jan/24 10:00 AM;b1;Fixed; really",Thanks,ENG-3,Duplicate,web,api,4.2,4.1,Linux
Sign in,ENG-1,101,Epic,Open,Engineering,Low,,,Ann Lee,a1,04/Jan/24 9:00 AM,,,,,,,,,,,,,
'''

LINEAR_CSV = '''"ID","Team","Title","Description","Status","Priority","Project","Creator",\
"Assignee","Labels","Created","Updated","Parent issue"
"OPS-7","Ops","Rotate keys","Every key","In Progress","No priority","","ann@example.com",\
"bob@example.com","security, infra","Fri Jan 05 2024 09:12:00 GMT+0000 (GMT)","","OPS-1"
'''

ADF = {"type": "doc", "content": [
    {"type": "paragraph", "content": [
        {"type": "text", "text": "Ask "}, {"type": "mention", "attrs": {"text": "@Bob"}},
        {"type": "hardBreak"},
        {"type": "text", "text": "docs", "marks": [
            {"type": "link", "attrs": {"href": "https://d.example.com"}}]}]},
    {"type": "bulletList", "content": [{"type": "listItem", "content": [
        {"type": "paragraph", "content": [{"type": "text", "text": "one"}]}]}]},
    {"type": "table", "content": [{"type": "tableRow", "content": [
        {"type": "tableCell", "content": [{"type": "paragraph", "content": [
            {"type": "text", "text": cell}]}]} for cell in ("a", "b")]}]}]}

JIRA_ISSUE = {
    "key": "ENG-5", "self": "https://acme.atlassian.net/rest/api/3/issue/1",
    "fields": {"summary": "Search is slow", "description": ADF, "status": {"name": "To Do"},
               "issuetype": {"name": "Task"}, "project": {"key": "ENG", "name": "Engineering"},
               "reporter": {"displayName": "Ann Lee"}, "assignee": None, "labels": ["speed"],
               "resolution": {"name": "Fixed"}, "components": [{"name": "search"}],
               "versions": [{"name": "4.1"}], "fixVersions": [{"name": "4.2"}],
               "environment": None,
               "created": "2024-01-05T09:12:00.000+0100", "parent": {"key": "ENG-1"},
               "issuelinks": [{"type": {"inward": "is blocked by"},
                               "inwardIssue": {"key": "ENG-3"}}],
               "comment": {"comments": [{"author": {"displayName": "Bob"}, "body": "Looking.",
                                         "created": "2024-01-06T09:12:00.000+0000"}]}}}

GITHUB_ISSUES = [
    {"number": 3, "title": "Crash", "state": "OPEN", "body": "It crashes.",
     "url": "https://github.com/acme/app/issues/3", "author": {"login": "ann", "name": "Ann Lee"},
     "labels": [{"name": "bug"}], "assignees": [{"login": "bob", "name": "Bob"}],
     "createdAt": "2024-01-05T09:12:00Z",
     "comments": [{"author": {"login": "bob"}, "body": "Same here.",
                   "createdAt": "2024-01-05T10:12:00Z"}]},
    {"number": 4, "title": "Fix the crash", "state": "closed", "body": None, "comments": 2,
     "html_url": "https://github.com/acme/app/pull/4", "user": {"login": "bob"},
     "url": "https://api.github.com/repos/acme/app/issues/4", "pull_request": {},
     "created_at": "2024-01-06T09:12:00Z", "updated_at": "2024-01-07T09:12:00Z"}]

LINEAR_ISSUES = {"data": {"issues": {"nodes": [
    {"identifier": "OPS-9", "title": "Backups", "priority": 2, "state": {"name": "Todo"},
     "creator": {"name": "Ann"}, "labels": {"nodes": [{"name": "infra"}]},
     "createdAt": "2024-01-05T09:12:00.123Z", "parent": {"identifier": "OPS-7"},
     "url": "https://linear.app/acme/issue/OPS-9"}]}}}


def slack_zip(files=None, folder="Acme export/", extra=None) -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        for name, content in (files or SLACK).items():
            archive.writestr(folder + name, json.dumps(content))
        for name, content in (extra or {}).items():
            archive.writestr(name, content)
    return data.getvalue()
