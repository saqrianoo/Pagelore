"""Custom metadata, versions (external_id, on_conflict), and documents from
text / JSON, web pages (a mock website) and S3 (a fake client), and sync."""
import json

import pytest

from fakes import FakeS3, FakeWeb

SITE = "https://docs.example.com"


@pytest.fixture
def pid(api):
    return api.create_project("sources")["project_id"]


def post(api, path, expect=200, **body):
    response = api.client.post(path, json=body)
    assert response.status_code == expect, response.text
    return response.json()


def statuses(response):
    return [r["status"] for r in response["results"]]


def by_key(api, pid):
    """{external_id: [(version, document_id, status)]} of the project's documents."""
    found = {}
    for d in api.documents(pid)["documents"]:
        found.setdefault(d["external_id"], []).append((d["version"], d["document_id"],
                                                       d["status"]))
    return {k: sorted(v) for k, v in found.items()}


def retrieve_files(api, pid, query, **filters):
    response = api.retrieve(pid, query=query, top_k=20, filters=filters)
    return sorted({r["file_name"] for r in response["results"]}), response


# ------------------------- metadata -------------------------

def test_upload_metadata_patch_and_filters(api, pid):
    legal = api.upload_one(pid, raw=("contract.txt", b"The contract renews every year."),
                           metadata=json.dumps({"team": "legal", "year": 2025,
                                                "tags": ["contract", "renewal"]}))
    hr = api.upload_one(pid, raw=("handbook.txt", b"The handbook explains every holiday."),
                        metadata=json.dumps({"team": "hr", "year": 2023}))
    api.upload_one(pid, raw=("misc.txt", b"Every note without metadata."))
    assert legal["metadata"] == {"team": "legal", "year": 2025, "tags": ["contract", "renewal"]}
    assert legal["source"] == "upload" and legal["external_id"] == "contract.txt"
    assert legal["version"] == 1

    def listed(**params):
        return sorted(d["file_name"] for d in api.documents(pid, **params)["documents"])

    assert listed(metadata=json.dumps({"team": "legal"})) == ["contract.txt"]
    assert listed(metadata=json.dumps({"tags": "renewal"})) == ["contract.txt"]
    assert listed(metadata=json.dumps({"year": {"$gte": 2024}})) == ["contract.txt"]
    assert listed(metadata=json.dumps({"team": {"$exists": False}})) == ["misc.txt"]
    assert listed(metadata=json.dumps({"$or": [{"team": "hr"}, {"year": 2025}]})) == \
        ["contract.txt", "handbook.txt"]
    assert listed(source="upload", external_id="handbook.txt") == ["handbook.txt"]
    bad = api.client.get(f"/api/v1/projects/{pid}/documents",
                         params={"metadata": '{"team": {"$regex": "x"}}'})
    assert bad.status_code == 400 and "unknown operator" in bad.text
    assert api.client.get(f"/api/v1/projects/{pid}/documents",
                          params={"metadata": "{nope"}).status_code == 400

    files, response = retrieve_files(api, pid, "every", metadata={"team": "legal"})
    assert files == ["contract.txt"]
    summary = response["documents"][0]
    assert summary["metadata"]["team"] == "legal" and summary["external_id"] == "contract.txt"
    assert summary["version"] == 1 and summary["source"] == "upload"
    assert "document_metadata" in summary
    assert retrieve_files(api, pid, "every", sources=["url"])[0] == []
    assert retrieve_files(api, pid, "every", external_ids=["misc.txt"])[0] == ["misc.txt"]
    api.retrieve(pid, expect=422, query="x", filters={"metadata": {"a": {"$bad": 1}}})

    # PATCH: merge (null removes), replace, re-key.
    url = f"/api/v1/projects/{pid}/documents/{hr['document_id']}"
    response = api.client.patch(url, json={"metadata": {"year": None, "team": "people"}})
    assert response.status_code == 200, response.text
    assert response.json()["metadata"] == {"team": "people"}
    assert retrieve_files(api, pid, "every", metadata={"team": "people"})[0] == ["handbook.txt"]
    response = api.client.patch(url, json={"metadata": {"x": 1}, "replace_metadata": True,
                                           "external_id": "policies/handbook"})
    assert response.json()["metadata"] == {"x": 1}
    assert response.json()["external_id"] == "policies/handbook"
    taken = api.client.patch(url, json={"external_id": "contract.txt"})
    assert taken.status_code == 400
    assert api.client.patch(url, json={}).status_code == 422
    assert api.client.patch(url, json={"metadata": {"a": {"b": 1}}}).status_code == 422
    assert api.client.patch(f"/api/v1/projects/{pid}/documents/99999",
                            json={"metadata": {"a": 1}}).status_code == 404


def test_upload_rejects_bad_metadata_and_external_id_with_many_files(api, pid):
    api.upload(pid, raw=[("a.txt", b"a")], metadata="[1, 2]", expect=400)
    api.upload(pid, raw=[("a.txt", b"a")], metadata='{"$x": 1}', expect=400)
    api.upload(pid, raw=[("a.txt", b"a"), ("b.txt", b"b")], external_id="k", expect=400)
    api.upload(pid, ["bundle.zip"], external_id="k", expect=400)
    api.upload(pid, raw=[("a.txt", b"a")], on_conflict="replace", expect=422)


# ------------------------- versions -------------------------

def test_new_version_replaces_the_old_one_completely(api, pid):
    first = api.upload_one(pid, raw=("policy.txt", b"Old policy: twenty vacation days."),
                           metadata=json.dumps({"team": "hr"}))
    collection = api.sql("select collection_name from projects where project_id = :p", p=pid)
    old_chunks = api.chunk_count(pid)
    old_file = list(api.env.files_dir.rglob(f"{first['file_hash']}*"))
    assert old_file and old_chunks > 0

    # Same content again: a duplicate, nothing changes.
    again = api.upload(pid, raw=[("policy.txt", b"Old policy: twenty vacation days.")])
    assert statuses(again) == ["duplicate"]

    upload = api.upload(pid, raw=[("policy.txt", b"New policy: thirty vacation days.")])
    result = upload["results"][0]
    assert result["status"] == "indexed" and result["replaces"] == [first["document_id"]]
    second = result["document"]
    assert second["version"] == 2 and second["external_id"] == "policy.txt"
    assert second["metadata"] == {"team": "hr"}          # inherited
    assert by_key(api, pid) == {"policy.txt": [(2, second["document_id"], "indexed")]}
    assert api.sql("select count(*) from chunks where document_id = :d",
                   d=first["document_id"]) == 0
    assert api.vector_count(collection) == api.chunk_count(pid)
    assert not any(p.exists() for p in old_file)
    files, response = retrieve_files(api, pid, "vacation days")
    assert all("thirty" in r["text"] for r in response["results"])

    # An explicit external_id ties another file name to the same document.
    third = api.upload(pid, raw=[("policy-2026.txt", b"Policy 2026: forty days.")],
                       external_id="policy.txt", metadata=json.dumps({"team": "people"}))
    doc = third["results"][0]["document"]
    assert doc["version"] == 3 and doc["metadata"] == {"team": "people"}
    assert [v for v, _, _ in by_key(api, pid)["policy.txt"]] == [3]


def test_on_conflict_skip_and_keep_both(api, pid):
    first = api.upload_one(pid, raw=("faq.txt", b"Question one and its answer."))
    skipped = api.upload(pid, raw=[("faq.txt", b"A different FAQ.")], on_conflict="skip")
    assert statuses(skipped) == ["skipped"]
    assert skipped["results"][0]["document"]["document_id"] == first["document_id"]

    both = api.upload(pid, raw=[("faq.txt", b"Another FAQ kept alongside.")],
                      on_conflict="keep_both")
    assert statuses(both) == ["indexed"] and both["results"][0]["replaces"] == []
    versions = by_key(api, pid)["faq.txt"]
    assert len(versions) == 2 and all(status == "indexed" for _, _, status in versions)

    # new_version now replaces both of them.
    latest = api.upload(pid, raw=[("faq.txt", b"The final FAQ.")])
    assert sorted(latest["results"][0]["replaces"]) == sorted(d for _, d, _ in versions)
    assert len(by_key(api, pid)["faq.txt"]) == 1


def test_failed_new_version_keeps_the_old_one(api, pid):
    api.upload_one(pid, raw=("data.json", b'{"a": 1}'))
    broken = api.upload(pid, raw=[("data.json", b'{"a": ')])
    assert statuses(broken) == ["failed"]
    versions = by_key(api, pid)["data.json"]
    assert [(v, s) for v, _, s in versions] == [(1, "indexed"), (2, "failed")]
    assert retrieve_files(api, pid, "a")[0] == ["data.json"]


# ------------------------- text and JSON -------------------------

def test_text_and_json_ingest(api, pid):
    path = f"/api/v1/projects/{pid}/documents/text"
    response = post(api, path, metadata={"origin": "api"}, items=[
        {"text": "# Title\n\nMarkdown body about apples.", "format": "markdown",
         "external_id": "note-1", "metadata": {"kind": "note"}},
        {"text": "Plain words about bananas."},
        {"json": {"fruit": "cherry", "colour": "red"}, "file_name": "cherry"},
        {"text": "<h1>Page</h1><p>About grapes.</p>", "file_name": "grapes.html"},
    ])
    assert statuses(response) == ["indexed"] * 4, response
    docs = [r["document"] for r in response["results"]]
    assert docs[0]["file_name"].endswith(".md") and docs[0]["external_id"] == "note-1"
    assert docs[0]["metadata"] == {"origin": "api", "kind": "note"}
    assert docs[0]["source"] == "text"
    assert docs[1]["file_name"].startswith("text-") and docs[1]["file_name"].endswith(".txt")
    assert docs[2]["file_name"] == "cherry.json" and docs[2]["loader"]
    assert docs[3]["file_name"] == "grapes.html"
    assert retrieve_files(api, pid, "cherry")[0][0] == "cherry.json"

    again = post(api, path, items=[{"text": "Plain words about bananas."}])
    assert statuses(again) == ["duplicate"]
    update = post(api, path, items=[{"text": "# Title\n\nNow about pears.",
                                     "format": "markdown", "external_id": "note-1"}])
    assert update["results"][0]["document"]["version"] == 2
    assert update["results"][0]["document"]["metadata"] == {"origin": "api", "kind": "note"}

    stored = post(api, path, process=False, items=[{"text": "Only stored."}])
    assert statuses(stored) == ["created"] and stored["processing"] == "none"

    for bad in ({"items": []}, {"items": [{"text": "a", "json": 1}]}, {"items": [{}]},
                {"items": [{"text": "  "}]}, {"items": [{"json": 1, "format": "html"}]},
                {"items": [{"text": "a", "metadata": {"a": {"b": 1}}}]},
                {"items": [{"text": "a"}], "chunking": {"strategy": "nope"}}):
        post(api, path, expect=422, **bad)
    post(api, "/api/v1/projects/9999/documents/text", expect=404, items=[{"text": "a"}])


# ------------------------- web pages -------------------------

def site_pages(**overrides):
    pages = {
        f"{SITE}/robots.txt": ("text/plain", "User-agent: *\nDisallow: /private\n"),
        f"{SITE}/": ("text/html", '<html><head><title>Home</title></head><body>'
                                  '<h1>Welcome</h1><p>Home of the docs.</p>'
                                  '<a href="/guide">Guide</a> <a href="/private/x">x</a>'
                                  '<a href="/files/manual.txt">Manual</a>'
                                  '<a href="https://other.org/">elsewhere</a></body></html>'),
        f"{SITE}/guide": ("text/html", "<html><body><h1>Guide</h1><p>Install the gizmo "
                                       "with care.</p></body></html>"),
        f"{SITE}/files/manual.txt": ("text/plain", "The manual explains the gizmo wiring."),
        f"{SITE}/private/x": ("text/html", "<p>secret</p>"),
    }
    pages.update(overrides)
    return pages


def test_url_crawl_versions_and_conditional_fetches(api, pid):
    web = FakeWeb(site_pages())
    api.env.app.state.web_transport = web.transport()
    path = f"/api/v1/projects/{pid}/documents/url"
    response = post(api, path, urls=[f"{SITE}/"], max_depth=1, metadata={"site": "docs"})
    assert response["counts"] == {"indexed": 3}, response
    assert response["stats"]["robots_blocked"] == 1 and response["stats"]["external"] == 1
    docs = {r["document"]["external_id"]: r["document"] for r in response["results"]}
    assert set(docs) == {f"{SITE}/", f"{SITE}/guide", f"{SITE}/files/manual.txt"}
    home = docs[f"{SITE}/"]
    assert home["file_name"] == "docs.example.com/index.html" and home["source"] == "url"
    assert home["source_uri"] == f"{SITE}/" and home["metadata"] == {"site": "docs"}
    assert home["source_info"]["etag"] and home["source_info"]["content_type"] == "text/html"
    assert web.fetched(f"{SITE}/private/x") == 0
    assert retrieve_files(api, pid, "gizmo wiring", sources=["url"])[0][0] == \
        "docs.example.com/files/manual.txt"

    # Again: unchanged pages answer 304 and are not re-imported.
    again = post(api, path, urls=[f"{SITE}/"], max_depth=1)
    assert again["counts"] == {"unchanged": 3}, again
    assert web.requests[-1][2].get("if-none-match")

    # A changed page becomes version 2 and replaces version 1.
    web.pages[f"{SITE}/guide"] = ("text/html", "<p>Install the gizmo upside down.</p>")
    changed = post(api, path, urls=[f"{SITE}/guide"])
    result = changed["results"][0]
    assert result["status"] == "indexed" and result["document"]["version"] == 2
    assert result["replaces"] == [docs[f"{SITE}/guide"]["document_id"]]
    assert result["document"]["metadata"] == {"site": "docs"}
    assert len(by_key(api, pid)[f"{SITE}/guide"]) == 1


def test_url_sitemaps_redirects_errors_and_limits(api, pid):
    sitemap = f"<urlset><url><loc>{SITE}/guide</loc></url>" \
              f"<url><loc>{SITE}/files/manual.txt</loc></url>" \
              f"<url><loc>{SITE}/gone</loc></url></urlset>"
    web = FakeWeb(site_pages(**{f"{SITE}/sitemap.xml": ("application/xml", sitemap),
                                f"{SITE}/old": (301, {"location": "/guide"})}))
    api.env.app.state.web_transport = web.transport()
    path = f"/api/v1/projects/{pid}/documents/url"

    response = post(api, path, urls=[f"{SITE}/sitemap.xml"])
    assert statuses(response) == ["indexed", "indexed", "missing"], response
    assert response["stats"]["sitemaps"] == 1

    moved = post(api, path, urls=[f"{SITE}/old"], process=False)
    result = moved["results"][0]
    # Same content as /guide, under another key: a duplicate of it.
    assert result["status"] == "duplicate" and result["source_uri"] == f"{SITE}/guide"

    limited = post(api, path, urls=[f"{SITE}/"], max_depth=1, max_pages=1)
    assert len(limited["results"]) == 1 and "max_pages" in limited["warnings"][0]
    capped = post(api, path, urls=[f"{SITE}/guide"], max_pages=10_000)
    assert "URL_MAX_PAGES" in capped["warnings"][0]

    blocked = post(api, path, urls=[f"{SITE}/private/x"])
    assert statuses(blocked) == ["rejected"] and "robots.txt" in blocked["results"][0]["message"]

    for url, code in (("http://127.0.0.1:8080/", 403), ("http://localhost/", 403),
                      ("http://10.0.0.1/", 403), ("ftp://example.com/", 400),
                      ("https://user:pw@example.com/", 400)):
        post(api, path, expect=code, urls=[url])
    post(api, path, expect=422, urls=[f"{SITE}/"], max_depth=11)
    post(api, path, expect=422, urls=[])


def test_url_background_import(api, pid):
    web = FakeWeb(site_pages())
    api.env.app.state.web_transport = web.transport()
    response = post(api, f"/api/v1/projects/{pid}/documents/url", urls=[f"{SITE}/guide"],
                    background=True)
    assert response["processing"] == "background" and response["results"] == []
    assert api.documents(pid, source="url")["documents"] == []  # queued, not run yet
    job = api.run_job(pid, response["job_id"])
    assert (job["kind"], job["status"]) == ("url", "succeeded"), job
    assert job["result"]["counts"] == {"indexed": 1}
    assert "stats" in job["result"] and job["result"]["warnings"] == []
    documents = api.documents(pid, source="url")["documents"]
    assert [(d["external_id"], d["status"]) for d in documents] == [(f"{SITE}/guide",
                                                                    "indexed")]


# ------------------------- S3 -------------------------

@pytest.fixture
def s3(api):
    client = FakeS3({"docs": {"reports/q1.txt": b"Revenue grew in the first quarter.",
                              "reports/q2.txt": b"Revenue fell in the second quarter.",
                              "reports/img/": b"",
                              "reports/notes.bin": b"\x00\x01binary",
                              "other/x.txt": b"Other prefix."}})
    api.env.app.state.s3_client = client
    return client


def test_s3_import_versions_and_unchanged(api, pid, s3):
    path = f"/api/v1/projects/{pid}/documents/s3"
    response = post(api, path, bucket="docs", prefix="reports/", metadata={"src": "s3"})
    by_name = {r["file_name"]: r for r in response["results"]}
    assert by_name["reports/q1.txt"]["status"] == "indexed", response
    assert by_name["reports/q2.txt"]["status"] == "indexed"
    assert by_name["reports/notes.bin"]["status"] == "unsupported"
    q1 = by_name["reports/q1.txt"]["document"]
    assert q1["external_id"] == "s3://docs/reports/q1.txt" and q1["source"] == "s3"
    assert q1["source_info"]["bucket"] == "docs" and q1["source_info"]["etag"]
    assert q1["metadata"] == {"src": "s3"} and response["stats"]["objects"] == 3

    gets = sum(1 for call in s3.calls if call[0] == "get")
    again = post(api, path, bucket="docs", prefix="reports/", include=["*.txt"])
    assert statuses(again) == ["unchanged", "unchanged"]
    assert sum(1 for call in s3.calls if call[0] == "get") == gets   # not downloaded

    s3.put("docs", "reports/q1.txt", b"Revenue doubled in the first quarter.")
    changed = post(api, path, bucket="docs", keys=["reports/q1.txt"])
    assert changed["results"][0]["document"]["version"] == 2
    assert changed["results"][0]["document"]["metadata"] == {"src": "s3"}
    assert len(by_key(api, pid)["s3://docs/reports/q1.txt"]) == 1

    limited = post(api, path, bucket="docs", max_objects=1)
    assert len(limited["results"]) == 1 and "max_objects" in limited["warnings"][0]


def test_s3_errors_and_bucket_allow_list(api, pid, s3, monkeypatch):
    path = f"/api/v1/projects/{pid}/documents/s3"
    post(api, path, expect=502, bucket="no-such-bucket")
    post(api, path, expect=404, bucket="docs", keys=["missing.txt"])
    post(api, path, expect=422, bucket="docs", keys=["a"], prefix="b/")
    monkeypatch.setenv("S3_BUCKETS", "archive, public")
    calls = len(s3.calls)
    post(api, path, expect=403, bucket="docs")
    assert len(s3.calls) == calls          # refused before any S3 request


# ------------------------- sync -------------------------

def test_sync_updates_reports_and_deletes_missing(api, pid, s3):
    web = FakeWeb(site_pages())
    api.env.app.state.web_transport = web.transport()
    post(api, f"/api/v1/projects/{pid}/documents/url", urls=[f"{SITE}/", f"{SITE}/guide"],
         chunking={"strategy": "fixed", "chunk_size": 200, "chunk_overlap": 0})
    post(api, f"/api/v1/projects/{pid}/documents/s3", bucket="docs",
         keys=["reports/q1.txt", "reports/q2.txt"])
    api.upload_one(pid, raw=("local.txt", b"Uploads are not synced."))

    sync = f"/api/v1/projects/{pid}/sync"
    quiet = post(api, sync)
    assert quiet["counts"] == {"unchanged": 4}, quiet
    assert quiet["stats"]["checked"] == 4

    web.pages[f"{SITE}/guide"] = ("text/html", "<p>A rewritten guide.</p>")
    del web.pages[f"{SITE}/"]
    s3.put("docs", "reports/q2.txt", b"Revenue recovered in the second quarter.")
    del s3.buckets["docs"]["reports/q1.txt"]

    report = post(api, sync)
    result = {r["source_uri"]: r for r in report["results"]}
    assert result[f"{SITE}/guide"]["status"] == "indexed"
    assert result[f"{SITE}/guide"]["document"]["chunking"]["strategy"] == "fixed"
    assert result["s3://docs/reports/q2.txt"]["status"] == "indexed"
    assert result[f"{SITE}/"]["status"] == "missing"
    assert result["s3://docs/reports/q1.txt"]["status"] == "missing"
    assert {k: len(v) for k, v in by_key(api, pid).items()} == {
        f"{SITE}/": 1, f"{SITE}/guide": 1, "s3://docs/reports/q1.txt": 1,
        "s3://docs/reports/q2.txt": 1, "local.txt": 1}

    only = post(api, sync, document_ids=[by_key(api, pid)[f"{SITE}/guide"][0][1]])
    assert statuses(only) == ["unchanged"]

    deleted = post(api, sync, delete_missing=True)
    assert sorted(statuses(deleted)) == ["deleted", "deleted", "unchanged", "unchanged"]
    assert set(by_key(api, pid)) == {f"{SITE}/guide", "s3://docs/reports/q2.txt", "local.txt"}
