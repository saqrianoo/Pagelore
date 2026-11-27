"""Web and S3 sources without a network: address and URL checks, the guarded
connection, fetching through a mock transport, links, sitemaps, robots.txt,
crawling, and S3 listing / downloads with a fake client."""
import gzip
import socket

import httpcore
import httpx
import pytest

from fakes import FakeS3, FakeWeb
from stores.sources import (SourceError, SourceMissingError, SourceNotAllowedError,
                            SourceTooLargeError)
from stores.sources.s3 import S3Reader, allowed_buckets, parse_s3_uri
from stores.sources.web import (CrawlOptions, GuardedBackend, KnownPage, Robots, WebCrawler,
                                WebFetcher, check_url, extract_links, file_name_for_url,
                                is_public_address, normalize_url, parse_sitemap)

SITE = "https://docs.example.com"


# ------------------------- addresses and URLs -------------------------

@pytest.mark.parametrize("address, public", [
    ("93.184.216.34", True),
    ("2606:4700::1111", True),
    ("10.0.0.1", False), ("172.16.5.4", False), ("192.168.1.1", False),
    ("127.0.0.1", False), ("0.0.0.0", False), ("169.254.169.254", False),
    ("100.64.0.1", False),          # shared / CGNAT
    ("224.0.0.1", False), ("255.255.255.255", False),
    ("::1", False), ("fe80::1", False), ("fd00::1", False), ("::", False),
    ("::ffff:127.0.0.1", False), ("::ffff:93.184.216.34", True),   # IPv4-mapped
    ("2002:7f00:1::", False),       # 6to4 of 127.0.0.1
    ("64:ff9b::a9fe:a9fe", False),  # NAT64 of 169.254.169.254
    ("not an ip", False),
])
def test_is_public_address(address, public):
    assert is_public_address(address) is public


@pytest.mark.parametrize("url, expected", [
    ("HTTPS://Docs.Example.COM", "https://docs.example.com/"),
    ("http://example.com:80/a?b=1#frag", "http://example.com/a?b=1"),
    ("https://example.com:8443/x", "https://example.com:8443/x"),
    ("https://example.com./x", "https://example.com/x"),
    ("ftp://example.com/x", None),
    ("mailto:someone@example.com", None),
    ("javascript:alert(1)", None),
    ("https://", None),
    ("https://example.com:99999/", None),
])
def test_normalize_url(url, expected):
    assert normalize_url(url) == expected


def test_normalize_url_resolves_relative_links():
    assert normalize_url("../b#x", "https://example.com/a/c/") == "https://example.com/a/b"
    assert normalize_url("//cdn.example.com/f.pdf", "https://example.com/") == \
        "https://cdn.example.com/f.pdf"


@pytest.mark.parametrize("url", ["http://127.0.0.1/", "http://[::1]/", "http://10.1.2.3/",
                                 "http://169.254.169.254/latest/meta-data/",
                                 "http://localhost:8000/", "http://db.internal/",
                                 "http://printer.local/", "http://app.localhost/"])
def test_check_url_refuses_private_hosts(url):
    with pytest.raises(SourceNotAllowedError):
        check_url(url)
    assert check_url(url, allow_private=True) == normalize_url(url)


@pytest.mark.parametrize("url", ["file:///etc/passwd", "gopher://example.com/",
                                 "https://user:pass@example.com/", "https://user@example.com/",
                                 "not a url"])
def test_check_url_refuses_bad_urls(url):
    with pytest.raises(ValueError):
        check_url(url, allow_private=True)


@pytest.mark.parametrize("url, content_type, expected", [
    ("https://example.com/", "text/html; charset=utf-8", "example.com/index.html"),
    ("https://example.com/docs/intro", "text/html", "example.com/docs/intro.html"),
    ("https://example.com/docs/intro.htm", "text/html", "example.com/docs/intro.htm"),
    ("https://example.com/report.pdf", "application/pdf", "example.com/report.pdf"),
    ("https://example.com/report.pdf", "application/octet-stream", "example.com/report.pdf"),
    ("https://example.com/download?id=3", "application/pdf", "example.com/download.pdf"),
    ("https://example.com/README.md", "text/plain", "example.com/README.md"),
    ("https://example.com/page.php", "text/html", "example.com/page.php.html"),
    ("https://example.com/a%20b.txt", "text/plain", "example.com/a b.txt"),
])
def test_file_name_for_url(url, content_type, expected):
    assert file_name_for_url(url, content_type) == expected


# ------------------------- the guarded connection -------------------------

def _resolving_to(monkeypatch, *addresses):
    def getaddrinfo(host, port, *args, **kwargs):
        return [(socket.AF_INET6 if ":" in a else socket.AF_INET, socket.SOCK_STREAM, 6, "",
                 (a, port)) for a in addresses]

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)


def test_guarded_backend_refuses_names_resolving_to_private_addresses(monkeypatch):
    _resolving_to(monkeypatch, "127.0.0.1", "::1")
    with pytest.raises(SourceNotAllowedError, match="non-public"):
        GuardedBackend().connect_tcp("rebinding.example.com", 80)


def test_guarded_backend_connects_to_the_checked_address(monkeypatch):
    _resolving_to(monkeypatch, "10.0.0.5", "93.184.216.34")
    connected = []

    def connect(self, host, port, *args, **kwargs):
        connected.append(host)
        return "stream"

    monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", connect)
    assert GuardedBackend().connect_tcp("example.com", 443) == "stream"
    assert connected == ["93.184.216.34"]   # the private address was dropped

    connected.clear()
    assert GuardedBackend(allow_private=True).connect_tcp("example.com", 443) == "stream"
    assert connected == ["10.0.0.5"]


def test_fetcher_with_the_guarded_transport_refuses_private_dns(monkeypatch, tmp_path):
    _resolving_to(monkeypatch, "192.168.0.10")
    with WebFetcher() as fetcher:
        with pytest.raises(SourceNotAllowedError):
            fetcher.fetch("http://intranet.example.com/", str(tmp_path / "page"), 1000)


# ------------------------- fetching -------------------------

def _fetcher(web: FakeWeb) -> WebFetcher:
    return WebFetcher(transport=web.transport())


def test_fetch_follows_redirects_and_reports_validators(tmp_path):
    web = FakeWeb({f"{SITE}/old": (301, {"location": "/new"}),
                   f"{SITE}/new": ("text/html", "<p>new page</p>")})
    path = tmp_path / "page"
    with _fetcher(web) as fetcher:
        resource = fetcher.fetch(f"{SITE}/old", str(path), 1000)
        assert resource.url == f"{SITE}/old" and resource.final_url == f"{SITE}/new"
        assert resource.is_html and resource.size == path.stat().st_size == 15
        assert resource.etag and len(resource.sha256) == 64

        again = fetcher.fetch(f"{SITE}/new", str(tmp_path / "again"), 1000, etag=resource.etag)
        assert again.not_modified and not (tmp_path / "again").exists()
    assert web.requests[0][2]["user-agent"] == "PageloreBot/0.1"


def test_fetch_refuses_redirects_to_private_addresses(tmp_path):
    web = FakeWeb({f"{SITE}/go": (302, {"location": "http://169.254.169.254/latest/"})})
    with _fetcher(web) as fetcher:
        with pytest.raises(SourceNotAllowedError):
            fetcher.fetch(f"{SITE}/go", str(tmp_path / "p"), 1000)
    assert web.fetched("http://169.254.169.254/latest/") == 0


def test_fetch_errors(tmp_path):
    web = FakeWeb({f"{SITE}/loop": (302, {"location": "/loop"}),
                   f"{SITE}/gone": (410, {}),
                   f"{SITE}/boom": (500, {}),
                   f"{SITE}/ftp": (302, {"location": "ftp://example.com/"}),
                   f"{SITE}/big": ("text/plain", "x" * 5000)})
    path = str(tmp_path / "p")
    with _fetcher(web) as fetcher:
        with pytest.raises(SourceError, match="redirects"):
            fetcher.fetch(f"{SITE}/loop", path, 1000)
        with pytest.raises(SourceMissingError) as missing:
            fetcher.fetch(f"{SITE}/gone", path, 1000)
        assert missing.value.status_code == 410
        with pytest.raises(SourceMissingError):
            fetcher.fetch(f"{SITE}/nothing-here", path, 1000)
        with pytest.raises(SourceError, match="HTTP 500"):
            fetcher.fetch(f"{SITE}/boom", path, 1000)
        with pytest.raises(SourceError, match="unsupported URL"):
            fetcher.fetch(f"{SITE}/ftp", path, 1000)
        with pytest.raises(SourceTooLargeError):
            fetcher.fetch(f"{SITE}/big", path, 1000)
        assert not (tmp_path / "p").exists()
        assert len(fetcher.fetch_bytes(f"{SITE}/big", 1000, truncate=True).body) == 1000


def test_fetch_counts_decompressed_bytes(tmp_path):
    bomb = gzip.compress(b"a" * 100_000)

    def handler(request):
        return httpx.Response(200, content=bomb, headers={"content-encoding": "gzip",
                                                          "content-type": "text/plain"})

    with WebFetcher(transport=httpx.MockTransport(handler)) as fetcher:
        with pytest.raises(SourceTooLargeError):
            fetcher.fetch(f"{SITE}/bomb", str(tmp_path / "p"), 10_000)


# ------------------------- links, sitemaps, robots.txt -------------------------

def test_extract_links():
    page = b"""<html><head><base href="https://example.com/docs/">
        <meta name="robots" content="noindex, nofollow"></head><body>
        <a href="intro">Intro</a> <a href="/about#team">About</a> <a href="intro">again</a>
        <a href="mailto:a@b.c">mail</a> <a href="javascript:void(0)">js</a>
        <map><area href="https://other.org/x"></map></body></html>"""
    links = extract_links(page, "https://example.com/start")
    assert links.links == ["https://example.com/docs/intro", "https://example.com/about",
                           "https://other.org/x"]
    assert links.noindex and links.nofollow
    assert not extract_links(b"<a href='/x'>x</a>", "https://e.com/").noindex


def test_parse_sitemap():
    urlset = b"""<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
        <url><loc> https://example.com/a?x=1&amp;y=2 </loc></url>
        <url><loc><![CDATA[https://example.com/b]]></loc></url></urlset>"""
    assert parse_sitemap(urlset) == ("urlset", ["https://example.com/a?x=1&y=2",
                                                "https://example.com/b"])
    index = b"<sitemapindex><sitemap><loc>https://example.com/s1.xml</loc></sitemap>" \
            b"</sitemapindex>"
    assert parse_sitemap(gzip.compress(index)) == ("sitemapindex",
                                                   ["https://example.com/s1.xml"])
    assert parse_sitemap(b"<html><body>no</body></html>") == (None, [])
    assert parse_sitemap(b"\x1f\x8bbroken") == (None, [])


def test_robots_rules():
    web = FakeWeb({f"{SITE}/robots.txt": ("text/plain",
                                          "User-agent: *\nDisallow: /private/\nCrawl-delay: 99\n"
                                          f"Sitemap: {SITE}/map.xml\n")})
    with _fetcher(web) as fetcher:
        robots = Robots.fetch(fetcher, SITE)
    assert robots.allowed(f"{SITE}/docs") and not robots.allowed(f"{SITE}/private/x")
    assert robots.crawl_delay() == 10.0   # capped
    assert robots.sitemaps() == [f"{SITE}/map.xml"]


def test_robots_missing_allows_and_server_error_disallows():
    with _fetcher(FakeWeb()) as fetcher:
        assert Robots.fetch(fetcher, SITE).allowed(f"{SITE}/anything")
    web = FakeWeb({f"{SITE}/robots.txt": (503, {})})
    with _fetcher(web) as fetcher:
        assert not Robots.fetch(fetcher, SITE).allowed(f"{SITE}/anything")


# ------------------------- crawling -------------------------

def page(*links, extra=""):
    return ("text/html", "<html><head>%s</head><body>%s</body></html>" % (
        extra, " ".join(f'<a href="{link}">{link}</a>' for link in links)))


def crawl(web, seeds, tmp_path, known=None, **options):
    with _fetcher(web) as fetcher:
        crawler = WebCrawler(fetcher, str(tmp_path), 10_000, known=known)
        pages = list(crawler.crawl(seeds, CrawlOptions(**{"max_pages": 100, **options})))
    return pages, crawler


def test_crawl_follows_links_within_depth_and_site(tmp_path):
    web = FakeWeb({
        f"{SITE}/": page("/a", "/b", "https://other.org/x", "https://www.docs.example.com/w"),
        f"{SITE}/a": page("/a/deep", "/"),
        f"{SITE}/b": page(),
        f"{SITE}/a/deep": page("/a/deeper"),
        "https://www.docs.example.com/w": page(),
    })
    pages, crawler = crawl(web, [f"{SITE}/"], tmp_path, max_depth=2)
    assert [(p.url, p.depth) for p in pages] == [
        (f"{SITE}/", 0), (f"{SITE}/a", 1), (f"{SITE}/b", 1),
        ("https://www.docs.example.com/w", 1), (f"{SITE}/a/deep", 2)]
    assert crawler.stats["external"] == 1 and web.fetched(f"{SITE}/a/deeper") == 0

    pages, _ = crawl(web, [f"{SITE}/"], tmp_path, max_depth=1, same_domain=False)
    assert "https://other.org/x" in [p.url for p in pages]   # (a 404 there)


def test_crawl_include_exclude_and_max_pages(tmp_path):
    web = FakeWeb({f"{SITE}/": page("/docs/1", "/docs/2", "/blog/1", "/docs/skip"),
                   f"{SITE}/docs/1": page(), f"{SITE}/docs/2": page(),
                   f"{SITE}/docs/skip": page(), f"{SITE}/blog/1": page()})
    pages, crawler = crawl(web, [f"{SITE}/"], tmp_path, max_depth=1, include=["/docs/*", "/"],
                           exclude=["*/skip"])
    assert [p.url for p in pages] == [f"{SITE}/", f"{SITE}/docs/1", f"{SITE}/docs/2"]
    assert crawler.stats["excluded"] == 2

    pages, crawler = crawl(web, [f"{SITE}/"], tmp_path, max_depth=1, max_pages=2)
    assert len(pages) == 2 and crawler.stats["not_fetched"] == 3
    assert "max_pages" in crawler.warnings[0]


def test_crawl_obeys_robots_txt_and_meta_tags(tmp_path):
    web = FakeWeb({
        f"{SITE}/robots.txt": ("text/plain", "User-agent: *\nDisallow: /private\n"),
        f"{SITE}/": page("/private/x", "/hidden", "/nofollow"),
        f"{SITE}/private/x": page(),
        f"{SITE}/hidden": page("/from-hidden", extra='<meta name="robots" content="noindex">'),
        f"{SITE}/from-hidden": page(),
        f"{SITE}/nofollow": page("/never", extra='<meta name="robots" content="nofollow">'),
        f"{SITE}/never": page(),
    })
    pages, crawler = crawl(web, [f"{SITE}/", f"{SITE}/private/y"], tmp_path, max_depth=2)
    assert [p.url for p in pages if p.resource] == [f"{SITE}/", f"{SITE}/nofollow",
                                                    f"{SITE}/from-hidden"]
    skipped = [p for p in pages if p.skipped]
    assert [p.url for p in skipped] == [f"{SITE}/private/y"]       # a seed: reported
    assert crawler.stats["robots_blocked"] == 2 and crawler.stats["noindex"] == 1
    assert web.fetched(f"{SITE}/private/x") == 0 and web.fetched(f"{SITE}/never") == 0

    pages, _ = crawl(web, [f"{SITE}/"], tmp_path, max_depth=2, respect_robots_txt=False)
    assert {f"{SITE}/private/x", f"{SITE}/hidden", f"{SITE}/never"} <= \
        {p.url for p in pages if p.resource}


def test_crawl_reads_sitemaps(tmp_path):
    sitemap = ("application/xml", f"<urlset><url><loc>{SITE}/s1</loc></url>"
                                  f"<url><loc>{SITE}/s2</loc></url>"
                                  "<url><loc>https://other.org/x</loc></url></urlset>")
    index = ("application/xml", f"<sitemapindex><sitemap><loc>{SITE}/map.xml</loc></sitemap>"
                                "</sitemapindex>")
    web = FakeWeb({f"{SITE}/robots.txt": ("text/plain", f"Sitemap: {SITE}/index.xml\n"),
                   f"{SITE}/index.xml": index, f"{SITE}/map.xml": sitemap,
                   f"{SITE}/": page(), f"{SITE}/s1": page(), f"{SITE}/s2": page()})
    pages, crawler = crawl(web, [f"{SITE}/"], tmp_path, use_sitemaps=True)
    assert [p.url for p in pages] == [f"{SITE}/", f"{SITE}/s1", f"{SITE}/s2"]
    assert crawler.stats["sitemaps"] == 2

    # A sitemap given as a URL is expanded, not imported.
    pages, crawler = crawl(web, [f"{SITE}/map.xml"], tmp_path)
    assert [p.url for p in pages] == [f"{SITE}/s1", f"{SITE}/s2"]
    assert crawler.stats["fetched"] == 2


def test_crawl_drops_redirect_duplicates_and_reports_errors(tmp_path):
    web = FakeWeb({f"{SITE}/": page("/alias", "/a", "/broken"),
                   f"{SITE}/alias": (301, {"location": "/a"}),
                   f"{SITE}/a": page()})
    pages, crawler = crawl(web, [f"{SITE}/"], tmp_path, max_depth=1)
    assert [p.url for p in pages if p.resource] == [f"{SITE}/", f"{SITE}/a"]
    assert crawler.stats["redirect_duplicates"] == 1
    errors = [p for p in pages if p.error]
    assert [p.url for p in errors] == [f"{SITE}/broken"]
    assert isinstance(errors[0].error, SourceMissingError)


def test_crawl_conditional_get_reads_links_from_the_kept_file(tmp_path):
    body = page("/child")
    web = FakeWeb({f"{SITE}/": body, f"{SITE}/child": page()})
    kept = tmp_path / "kept.html"
    kept.write_text(body[1])
    import hashlib
    etag = f'"{hashlib.md5(body[1].encode()).hexdigest()}"'
    known = {f"{SITE}/": KnownPage(etag=etag, last_modified=None, content_type="text/html",
                                   path=str(kept))}
    pages, _ = crawl(web, [f"{SITE}/"], tmp_path, known=known.get, max_depth=1)
    assert pages[0].resource.not_modified
    assert [p.url for p in pages] == [f"{SITE}/", f"{SITE}/child"]   # links still followed


# ------------------------- S3 -------------------------

def test_s3_helpers():
    assert parse_s3_uri("s3://bucket/a/b.txt") == ("bucket", "a/b.txt")
    with pytest.raises(ValueError):
        parse_s3_uri("https://bucket/a")
    with pytest.raises(ValueError):
        parse_s3_uri("s3:///key")
    assert allowed_buckets(" a, b ,,") == {"a", "b"} and allowed_buckets("") is None


def test_s3_listing(tmp_path):
    client = FakeS3({"docs": {"a/1.txt": b"one", "a/2.pdf": b"two", "a/sub/": b"",
                              "a/sub/3.txt": b"three", "b/4.txt": b"four"}})
    reader = S3Reader(client)
    objects, truncated = reader.list_objects("docs", "a/")
    assert [o.key for o in objects] == ["a/1.txt", "a/2.pdf", "a/sub/3.txt"] and not truncated
    assert objects[0].uri == "s3://docs/a/1.txt" and objects[0].size == 3
    assert objects[0].etag and '"' not in objects[0].etag

    objects, _ = reader.list_objects("docs", include=["*.txt"], exclude=["a/sub/*"])
    assert [o.key for o in objects] == ["a/1.txt", "b/4.txt"]
    objects, truncated = reader.list_objects("docs", max_objects=2)
    assert len(objects) == 2 and truncated

    objects, _ = reader.list_objects("docs", keys=["b/4.txt"])
    assert objects[0].size == 4
    with pytest.raises(SourceMissingError):
        reader.list_objects("docs", keys=["nope.txt"])
    with pytest.raises(SourceError, match="does not exist"):
        reader.list_objects("missing-bucket")


def test_s3_bucket_allow_list_and_downloads(tmp_path):
    client = FakeS3({"docs": {"big.bin": b"x" * 2000, "ok.txt": b"hello"}})
    reader = S3Reader(client, buckets={"docs"})
    with pytest.raises(SourceNotAllowedError):
        reader.list_objects("secrets")
    assert not any(call[1] == "secrets" for call in client.calls)

    obj = reader.head("docs", "ok.txt")
    size, digest = reader.download(obj, str(tmp_path / "ok"), 1000)
    assert size == 5 and (tmp_path / "ok").read_bytes() == b"hello" and len(digest) == 64
    with pytest.raises(SourceTooLargeError):
        reader.download(reader.head("docs", "big.bin"), str(tmp_path / "big"), 1000)
    assert not (tmp_path / "big").exists()
    with pytest.raises(ValueError):
        reader.head("docs", "folder/")
