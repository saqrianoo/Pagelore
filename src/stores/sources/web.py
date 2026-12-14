"""Reading web pages for ingestion: a guarded fetcher and a site crawler.

Safety (API users choose the URLs, the server fetches them):

* only http and https, without credentials in the URL;
* every connection goes to an address checked *after* DNS, at connect time,
  so a URL, a redirect or a DNS answer that changes between checks can not
  reach private, loopback, link-local or other non-public addresses unless
  URL_ALLOW_PRIVATE_NETWORKS is on (SSRF);
* proxies from the environment are ignored (they would skip that check);
* redirects are followed one by one (at most 10), each one checked;
* bodies are streamed to disk, decompressed, and stopped past the size limit.
"""
import fnmatch
import hashlib
import html
import importlib.util
import ipaddress
import logging
import mimetypes
import os
import re
import socket
import time
import zlib
from collections import deque
from dataclasses import dataclass, field
from typing import Callable, Deque, Dict, Iterator, List, Optional, Set, Tuple
from urllib.parse import unquote, urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

import httpcore
import httpx

from .SourceErrors import (SourceError, SourceMissingError, SourceNotAllowedError,
                           SourceTooLargeError)

logger = logging.getLogger("pagelore.sources")

MAX_REDIRECTS = 10
READ_BLOCK = 64 * 1024
ROBOTS_MAX_BYTES = 512 * 1024             # what Google reads of a robots.txt
SITEMAP_MAX_BYTES = 50 * 1024 * 1024      # the sitemaps.org limit (uncompressed)
MAX_SITEMAPS = 50                         # sitemap files read per crawl
MAX_SITEMAP_NESTING = 3                   # sitemap index -> sitemap -> ...
MAX_ROBOTS_CRAWL_DELAY = 10.0             # seconds; robots.txt asking more is capped

_NAT64 = ipaddress.ip_network("64:ff9b::/96")

# Media type -> the extension loaders know it by.
CONTENT_TYPE_EXTENSIONS = {
    "text/html": "html",
    "application/xhtml+xml": "html",
    "text/plain": "txt",
    "text/markdown": "md",
    "text/x-markdown": "md",
    "application/pdf": "pdf",
    "application/json": "json",
    "application/ld+json": "json",
    "text/csv": "csv",
    "text/tab-separated-values": "tsv",
    "application/xml": "xml",
    "text/xml": "xml",
    "application/rss+xml": "rss",
    "application/atom+xml": "atom",
    "application/rtf": "rtf",
    "text/rtf": "rtf",
    "application/msword": "doc",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.ms-powerpoint": "ppt",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
    "application/vnd.ms-excel": "xls",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/vnd.oasis.opendocument.text": "odt",
    "application/vnd.oasis.opendocument.presentation": "odp",
    "application/vnd.oasis.opendocument.spreadsheet": "ods",
    "application/epub+zip": "epub",
    "message/rfc822": "eml",
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/webp": "webp",
    "image/gif": "gif",
    "image/tiff": "tiff",
    "image/bmp": "bmp",
    "audio/mpeg": "mp3",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "video/mp4": "mp4",
}
# Types that say nothing about the format: the URL's extension decides.
GENERIC_CONTENT_TYPES = ("", "application/octet-stream", "binary/octet-stream",
                         "application/x-download", "application/force-download",
                         "application/unknown")
HTML_EXTENSIONS = ("html", "htm", "xhtml", "shtml")
HTML_CONTENT_TYPES = ("text/html", "application/xhtml+xml")


# ------------------------- addresses and URLs -------------------------

def is_public_address(address: str) -> bool:
    """Whether an IP address is on the public internet (not private,
    loopback, link-local, multicast, reserved, shared/CGNAT, ...)."""
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        # IPv4 inside IPv6: judge the IPv4 address.
        if ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        elif ip.sixtofour is not None:
            ip = ip.sixtofour
        elif ip in _NAT64:
            ip = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return ip.is_global and not (ip.is_multicast or ip.is_reserved or ip.is_unspecified
                                 or ip.is_loopback or ip.is_link_local or ip.is_private)


def normalize_url(url: str, base: Optional[str] = None) -> Optional[str]:
    """An absolute http(s) URL without its fragment, with a lower-case
    scheme and host, no default port and at least ``/`` as path; None if the
    URL is not http(s) or not valid."""
    url = (url or "").strip()
    try:
        if base:
            url = urljoin(base, url)
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").rstrip(".")
    if scheme not in ("http", "https") or not host:
        return None
    netloc = f"[{host}]" if ":" in host else host
    if port is not None and port != {"http": 80, "https": 443}[scheme]:
        netloc = f"{netloc}:{port}"
    if parts.username is not None or parts.password is not None:
        netloc = "@" + netloc  # kept so ``check_url`` can refuse it
    return urlunsplit((scheme, netloc, parts.path or "/", parts.query, ""))


def host_key(url: str) -> str:
    """The host a crawl stays on: ``www.`` is the same site."""
    host = urlsplit(url).hostname or ""
    return host[4:] if host.startswith("www.") else host


def origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def check_url(url: str, allow_private: bool = False) -> str:
    """The normalized URL; ValueError if it is not a valid http(s) URL,
    SourceNotAllowedError if the server's policy refuses it. Host names are
    checked again after DNS, at connect time."""
    normalized = normalize_url(url)
    if normalized is None:
        raise ValueError(f"Not an http(s) URL: {url[:200]!r}.")
    parts = urlsplit(normalized)
    if "@" in parts.netloc:
        raise ValueError(f"URLs with credentials are not accepted: {url[:200]!r}.")
    host = parts.hostname or ""
    if not allow_private:
        try:
            ipaddress.ip_address(host)
            literal = True
        except ValueError:
            literal = False
        if literal and not is_public_address(host):
            raise SourceNotAllowedError(
                f"{host} is not a public address (URL_ALLOW_PRIVATE_NETWORKS is off).")
        if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
            raise SourceNotAllowedError(
                f"{host} is not a public host (URL_ALLOW_PRIVATE_NETWORKS is off).")
    return normalized


def media_type(content_type: Optional[str]) -> str:
    return (content_type or "").split(";", 1)[0].strip().lower()


def file_name_for_url(url: str, content_type: Optional[str],
                      supported: Callable[[str], bool] = lambda name: True) -> str:
    """A document file name for a fetched URL: host and path, with an
    extension the content type agrees with (``example.com/docs/intro.html``,
    ``example.com/index.html`` for ``/``)."""
    parts = urlsplit(url)
    path = unquote(parts.path or "/")
    if path.endswith("/"):
        path += "index"
    name = f"{parts.hostname}{path}"
    base = name.rsplit("/", 1)[-1]
    current = base.rsplit(".", 1)[-1].lower() if "." in base else ""
    kind = media_type(content_type)
    wanted = CONTENT_TYPE_EXTENSIONS.get(kind)
    if wanted is None and kind not in GENERIC_CONTENT_TYPES:
        guessed = mimetypes.guess_extension(kind, strict=False)
        wanted = guessed.lstrip(".") if guessed else None

    if current:
        if kind in GENERIC_CONTENT_TYPES or wanted is None or current == wanted:
            return name
        if wanted == "html" and current in HTML_EXTENSIONS:
            return name
        # Source code, Markdown, CSV, ... served as text/plain or XML.
        if wanted in ("txt", "xml") and supported(name):
            return name
    return f"{name}.{wanted}" if wanted else name


# ------------------------- the guarded transport -------------------------

class GuardedBackend(httpcore.SyncBackend):
    """Connects only to public addresses (unless ``allow_private``): the
    host is resolved here and the checked address is the one connected to,
    so DNS can not answer differently between the check and the connection."""

    def __init__(self, allow_private: bool = False):
        self.allow_private = allow_private

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except (socket.gaierror, UnicodeError) as error:
            raise httpcore.ConnectError(f"Can not resolve {host}: {error}")
        addresses: List[str] = []
        for _family, _type, _proto, _name, sockaddr in infos:
            if sockaddr[0] not in addresses:
                addresses.append(sockaddr[0])
        if not self.allow_private:
            addresses = [a for a in addresses if is_public_address(a)]
            if not addresses:
                raise SourceNotAllowedError(
                    f"{host} resolves to a non-public address (URL_ALLOW_PRIVATE_NETWORKS "
                    "is off).")
        error: Optional[Exception] = None
        for address in addresses:
            try:
                return super().connect_tcp(address, port, timeout, local_address,
                                           socket_options)
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as e:
                error = e
        raise error


class GuardedTransport(httpx.HTTPTransport):
    """``httpx.HTTPTransport`` connecting through ``GuardedBackend`` (TLS
    still verifies the host name)."""

    def __init__(self, allow_private: bool = False):
        super().__init__(trust_env=False)
        self._pool = httpcore.ConnectionPool(
            ssl_context=httpx.create_ssl_context(trust_env=False),
            max_connections=10,
            max_keepalive_connections=5,
            keepalive_expiry=5.0,
            network_backend=GuardedBackend(allow_private),
        )


# ------------------------- fetching -------------------------

@dataclass
class FetchedResource:
    url: str                          # as asked for
    final_url: str                    # after redirects
    status_code: int
    content_type: str = ""            # media type, lower case
    etag: Optional[str] = None
    last_modified: Optional[str] = None
    not_modified: bool = False        # 304: the validators still hold
    path: Optional[str] = None        # where the body was written
    size: int = 0
    sha256: Optional[str] = None
    body: Optional[bytes] = None      # ``fetch_bytes``

    @property
    def is_html(self) -> bool:
        return self.content_type in HTML_CONTENT_TYPES

    def info(self) -> dict:
        """What is stored as the document's source_info."""
        info = {"final_url": self.final_url, "status_code": self.status_code,
                "content_type": self.content_type or None, "etag": self.etag,
                "last_modified": self.last_modified}
        return {k: v for k, v in info.items() if v is not None}


class WebFetcher:
    """GETs URLs through the guarded transport (or ``transport``, in tests)."""

    def __init__(self, timeout: float = 30, user_agent: str = "PageloreBot/0.1",
                 allow_private: bool = False,
                 transport: Optional[httpx.BaseTransport] = None):
        self.allow_private = allow_private
        self.user_agent = user_agent
        self.client = httpx.Client(
            transport=transport or GuardedTransport(allow_private),
            timeout=httpx.Timeout(timeout),
            headers={"User-Agent": user_agent},
            follow_redirects=False,
            trust_env=False,
        )

    @classmethod
    def from_settings(cls, settings, transport: Optional[httpx.BaseTransport] = None):
        return cls(timeout=settings.URL_FETCH_TIMEOUT_SECONDS,
                   user_agent=settings.URL_USER_AGENT,
                   allow_private=settings.URL_ALLOW_PRIVATE_NETWORKS,
                   transport=transport)

    def close(self) -> None:
        self.client.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def check(self, url: str) -> str:
        return check_url(url, self.allow_private)

    def fetch(self, url: str, path: str, max_bytes: int, etag: Optional[str] = None,
              last_modified: Optional[str] = None) -> FetchedResource:
        """Download ``url`` to ``path`` (with its sha256). With ``etag`` /
        ``last_modified`` the request is conditional: an unchanged resource
        comes back ``not_modified`` and nothing is written."""
        return self._get(url, max_bytes, path=path, etag=etag, last_modified=last_modified)

    def fetch_bytes(self, url: str, max_bytes: int, truncate: bool = False) -> FetchedResource:
        """The body in memory (robots.txt, sitemaps); ``truncate`` keeps the
        first ``max_bytes`` instead of failing."""
        return self._get(url, max_bytes, truncate=truncate)

    def _get(self, url: str, max_bytes: int, path: Optional[str] = None,
             etag: Optional[str] = None, last_modified: Optional[str] = None,
             truncate: bool = False) -> FetchedResource:
        headers = {}
        if etag:
            headers["If-None-Match"] = etag
        if last_modified:
            headers["If-Modified-Since"] = last_modified
        current = self.check(url)
        for _ in range(MAX_REDIRECTS + 1):
            try:
                with self.client.stream("GET", current, headers=headers) as response:
                    status = response.status_code
                    location = response.headers.get("location")
                    if status in (301, 302, 303, 307, 308) and location:
                        target = normalize_url(location, current)
                        if target is None:
                            raise SourceError(f"{current} redirects to an unsupported URL "
                                              f"({location[:200]!r}).", status)
                        try:
                            current = self.check(target)
                        except ValueError as error:
                            raise SourceError(f"{current} redirects to {error}", status)
                        continue
                    resource = FetchedResource(
                        url=url, final_url=current, status_code=status,
                        content_type=media_type(response.headers.get("content-type")),
                        etag=response.headers.get("etag"),
                        last_modified=response.headers.get("last-modified"))
                    if status == 304:
                        resource.not_modified = True
                        resource.etag = resource.etag or etag
                        resource.last_modified = resource.last_modified or last_modified
                        return resource
                    if status in (404, 410):
                        raise SourceMissingError(f"{current}: HTTP {status} (gone).", status)
                    if status >= 400:
                        raise SourceError(f"{current}: HTTP {status}.", status)
                    if status >= 300:
                        raise SourceError(f"{current}: unexpected HTTP {status}.", status)
                    self._read_body(response, resource, max_bytes, path, truncate)
                    return resource
            except SourceError:
                raise
            except httpx.TimeoutException:
                raise SourceError(f"{current}: timed out.")
            except httpx.HTTPError as error:
                raise SourceError(f"{current}: can not be fetched ({error}).")
        raise SourceError(f"{url}: more than {MAX_REDIRECTS} redirects.")

    @staticmethod
    def _too_large(url: str, max_bytes: int) -> SourceTooLargeError:
        return SourceTooLargeError(f"{url} is larger than {max_bytes // (1024 * 1024)} MB "
                                   "(FILE_MAX_SIZE_MB).")

    def _read_body(self, response: httpx.Response, resource: FetchedResource, max_bytes: int,
                   path: Optional[str], truncate: bool) -> None:
        declared = response.headers.get("content-length")
        encoded = response.headers.get("content-encoding", "identity") != "identity"
        if not truncate and not encoded and declared and declared.isdigit() and \
                int(declared) > max_bytes:
            raise self._too_large(resource.final_url, max_bytes)
        digest = hashlib.sha256()
        size = 0
        chunks: List[bytes] = []
        out = open(path, "wb") if path is not None else None
        try:
            # Decompressed bytes are counted: a small gzip can not expand past the limit.
            for block in response.iter_bytes(READ_BLOCK):
                if size + len(block) > max_bytes:
                    if truncate:
                        block = block[:max_bytes - size]
                    else:
                        raise self._too_large(resource.final_url, max_bytes)
                size += len(block)
                digest.update(block)
                if out is not None:
                    out.write(block)
                else:
                    chunks.append(block)
                if truncate and size >= max_bytes:
                    break
        except BaseException:
            if out is not None:
                out.close()
                os.remove(path)
                out = None
            raise
        finally:
            if out is not None:
                out.close()
        resource.size = size
        resource.sha256 = digest.hexdigest()
        resource.path = path
        if path is None:
            resource.body = b"".join(chunks)


# ------------------------- links, sitemaps, robots.txt -------------------------

@dataclass
class PageLinks:
    links: List[str] = field(default_factory=list)
    nofollow: bool = False     # <meta name="robots" content="nofollow">
    noindex: bool = False      # <meta name="robots" content="noindex">


def extract_links(data: bytes, base_url: str) -> PageLinks:
    """The http(s) links of an HTML page (``<a>`` / ``<area>``, resolved
    against ``<base>``), and its robots meta tags."""
    from bs4 import BeautifulSoup

    parser = "lxml" if importlib.util.find_spec("lxml") else "html.parser"
    soup = BeautifulSoup(data, parser)
    base = soup.find("base", href=True)
    if base is not None:
        base_url = normalize_url(base["href"], base_url) or base_url
    result = PageLinks()
    for meta in soup.find_all("meta", attrs={"name": True, "content": True}):
        if str(meta["name"]).strip().lower() in ("robots", "pagelorebot"):
            directives = {d.strip().lower() for d in str(meta["content"]).split(",")}
            result.nofollow |= bool(directives & {"nofollow", "none"})
            result.noindex |= bool(directives & {"noindex", "none"})
    seen: Set[str] = set()
    for anchor in soup.find_all(["a", "area"], href=True):
        url = normalize_url(str(anchor["href"]), base_url)
        if url is not None and url not in seen:
            seen.add(url)
            result.links.append(url)
    return result


_SITEMAP_KIND = re.compile(rb"<(?:[\w.-]+:)?(urlset|sitemapindex)[\s>]", re.I)
_LOC = re.compile(rb"<(?:[\w.-]+:)?loc\s*>\s*(?:<!\[CDATA\[)?\s*(.*?)\s*(?:\]\]>)?\s*"
                  rb"</(?:[\w.-]+:)?loc\s*>", re.I | re.S)


def gunzip(data: bytes, max_bytes: int) -> bytes:
    decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)
    try:
        out = decompressor.decompress(data, max_bytes + 1)
    except zlib.error as error:
        raise SourceError(f"Not a valid gzip file: {error}")
    if len(out) > max_bytes:
        raise SourceTooLargeError(f"The sitemap is larger than {max_bytes // (1024 * 1024)} MB "
                                  "uncompressed.")
    return out


def parse_sitemap(data: bytes) -> Tuple[Optional[str], List[str]]:
    """``("urlset" | "sitemapindex", locations)`` of an XML sitemap (gzip
    too); ``(None, [])`` if ``data`` is not one."""
    if data[:2] == b"\x1f\x8b":
        try:
            data = gunzip(data, SITEMAP_MAX_BYTES)
        except SourceError:
            return None, []
    match = _SITEMAP_KIND.search(data[:64 * 1024])
    if match is None:
        return None, []
    locations = [html.unescape(loc.decode("utf-8", "replace")).strip()
                 for loc in _LOC.findall(data)]
    return match.group(1).decode().lower(), [loc for loc in locations if loc]


def might_be_sitemap(resource: FetchedResource) -> bool:
    path = urlsplit(resource.final_url).path.lower()
    return "xml" in resource.content_type or "gzip" in resource.content_type or \
        path.endswith((".xml", ".xml.gz"))


class Robots:
    """robots.txt rules for one origin."""

    def __init__(self, parser: RobotFileParser, user_agent: str):
        self.parser = parser
        self.user_agent = user_agent

    @classmethod
    def fetch(cls, fetcher: WebFetcher, site: str) -> "Robots":
        """Missing or 4xx: everything allowed. 5xx: nothing (RFC 9309)."""
        parser = RobotFileParser()
        try:
            resource = fetcher.fetch_bytes(f"{site}/robots.txt", ROBOTS_MAX_BYTES, truncate=True)
            parser.parse(resource.body.decode("utf-8", "replace").splitlines())
        except SourceError as error:
            parser.parse([])
            if error.status_code is not None and error.status_code >= 500:
                parser.disallow_all = True
        return cls(parser, fetcher.user_agent)

    def allowed(self, url: str) -> bool:
        return self.parser.can_fetch(self.user_agent, url)

    def crawl_delay(self) -> float:
        try:
            delay = float(self.parser.crawl_delay(self.user_agent) or 0)
        except (TypeError, ValueError):
            delay = 0.0
        return min(max(delay, 0.0), MAX_ROBOTS_CRAWL_DELAY)

    def sitemaps(self) -> List[str]:
        return list(self.parser.site_maps() or [])


# ------------------------- crawling -------------------------

@dataclass
class CrawlOptions:
    max_depth: int = 0                 # 0: only the given URLs (and sitemap entries)
    max_pages: int = 1
    same_domain: bool = True           # follow links only on the seeds' hosts
    include: List[str] = field(default_factory=list)   # URL globs; empty = all
    exclude: List[str] = field(default_factory=list)
    use_sitemaps: bool = False         # also read the sites' sitemaps
    respect_robots_txt: bool = True


@dataclass
class KnownPage:
    """What the project has of a URL: validators for a conditional GET, and
    the kept file to read links from if it did not change."""

    etag: Optional[str] = None
    last_modified: Optional[str] = None
    content_type: Optional[str] = None
    path: Optional[str] = None


@dataclass
class CrawledPage:
    url: str                                   # as requested (the document key)
    depth: int
    resource: Optional[FetchedResource] = None
    error: Optional[SourceError] = None
    skipped: Optional[str] = None              # why a given URL was not fetched


def _matches(url: str, patterns: List[str]) -> bool:
    parts = urlsplit(url)
    path = parts.path + (f"?{parts.query}" if parts.query else "")
    return any(fnmatch.fnmatchcase(url, p) or fnmatch.fnmatchcase(path, p) for p in patterns)


class WebCrawler:
    """Breadth-first crawl from seed URLs: sitemaps among them are expanded,
    links are followed up to ``max_depth`` on the same site, robots.txt is
    obeyed, and at most ``max_pages`` pages are fetched. Pages are yielded
    as they are downloaded (into ``work_dir``); ``stats`` counts the rest."""

    def __init__(self, fetcher: WebFetcher, work_dir: str, max_bytes: int,
                 delay_seconds: float = 0.0,
                 known: Optional[Callable[[str], Optional[KnownPage]]] = None):
        self.fetcher = fetcher
        self.work_dir = work_dir
        self.max_bytes = max_bytes
        self.delay_seconds = delay_seconds
        self.known = known or (lambda url: None)
        self.stats: Dict[str, int] = {"fetched": 0, "sitemaps": 0, "robots_blocked": 0,
                                      "noindex": 0, "excluded": 0, "external": 0,
                                      "not_fetched": 0, "redirect_duplicates": 0}
        self.warnings: List[str] = []
        self._robots: Dict[str, Robots] = {}
        self._last_request = 0.0
        self._options = CrawlOptions()
        self._hosts: Set[str] = set()
        self._seen: Set[str] = set()
        self._queue: Deque[Tuple[str, int, bool]] = deque()
        self._sitemaps_read = 0

    # --- helpers ---

    def robots(self, url: str) -> Robots:
        site = origin(url)
        if site not in self._robots:
            self._robots[site] = Robots.fetch(self.fetcher, site)
        return self._robots[site]

    def _pause(self, url: str) -> None:
        delay = self.delay_seconds
        if self._options.respect_robots_txt:
            delay = max(delay, self.robots(url).crawl_delay())
        wait = self._last_request + delay - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self._last_request = time.monotonic()

    def _consider(self, url: str, depth: int) -> None:
        """Queue a discovered URL if the crawl's rules allow it."""
        if url in self._seen:
            return
        options = self._options
        if options.same_domain and host_key(url) not in self._hosts:
            self.stats["external"] += 1
            return
        if (options.include and not _matches(url, options.include)) or \
                (options.exclude and _matches(url, options.exclude)):
            self.stats["excluded"] += 1
            return
        try:
            self.fetcher.check(url)
        except (SourceNotAllowedError, ValueError):
            self.stats["excluded"] += 1
            return
        self._seen.add(url)
        self._queue.append((url, depth, False))

    def _expand_sitemap(self, url: str, data: Optional[bytes] = None, nesting: int = 0,
                        quiet: bool = False) -> bool:
        """Queue a sitemap's pages (reading nested sitemaps); False if ``url``
        is not a sitemap."""
        if data is None:
            if self._sitemaps_read >= MAX_SITEMAPS:
                return False
            try:
                if self._options.respect_robots_txt and not self.robots(url).allowed(url):
                    return False
                data = self.fetcher.fetch_bytes(url, SITEMAP_MAX_BYTES).body
            except SourceError as error:
                if not quiet:
                    self.warnings.append(f"Sitemap {url}: {error}")
                return False
        kind, locations = parse_sitemap(data)
        if kind is None:
            return False
        self._sitemaps_read += 1
        self.stats["sitemaps"] += 1
        for location in locations:
            target = normalize_url(location, url)
            if target is None:
                continue
            if kind == "sitemapindex":
                if nesting + 1 < MAX_SITEMAP_NESTING:
                    self._expand_sitemap(target, nesting=nesting + 1)
            else:
                self._consider(target, 0)
        return True

    def _find_sitemaps(self, site: str) -> None:
        """``Sitemap:`` lines of robots.txt, else ``/sitemap.xml``."""
        listed = self.robots(site).sitemaps()
        for url in listed or [f"{site}/sitemap.xml"]:
            target = normalize_url(url, site)
            if target is not None:
                self._expand_sitemap(target, quiet=not listed)

    # --- the crawl ---

    def crawl(self, seeds: List[str], options: CrawlOptions) -> Iterator[CrawledPage]:
        self._options = options
        for seed in seeds:
            self._hosts.add(host_key(seed))
            if seed not in self._seen:
                self._seen.add(seed)
                self._queue.append((seed, 0, True))
        if options.use_sitemaps:
            for site in dict.fromkeys(origin(seed) for seed in seeds):
                self._find_sitemaps(site)

        fetched_finals: Set[str] = set()
        while self._queue and self.stats["fetched"] < options.max_pages:
            url, depth, is_seed = self._queue.popleft()
            if options.respect_robots_txt and not self.robots(url).allowed(url):
                self.stats["robots_blocked"] += 1
                if is_seed:
                    yield CrawledPage(url, depth, skipped="Disallowed by the site's robots.txt "
                                                          "(respect_robots_txt).")
                continue

            known = self.known(url)
            conditional = known is not None and (
                depth >= options.max_depth or known.path is not None or
                media_type(known.content_type) not in HTML_CONTENT_TYPES)
            self._pause(url)
            self.stats["fetched"] += 1
            path = os.path.join(self.work_dir, f"page-{self.stats['fetched']}")
            try:
                resource = self.fetcher.fetch(
                    url, path, self.max_bytes,
                    etag=known.etag if conditional else None,
                    last_modified=known.last_modified if conditional else None)
            except SourceError as error:
                yield CrawledPage(url, depth, error=error)
                continue

            if resource.final_url != url:
                if is_seed:
                    self._hosts.add(host_key(resource.final_url))
                if resource.final_url in fetched_finals or \
                        (not is_seed and resource.final_url in self._seen):
                    # Another URL of a page this crawl has (or will have).
                    self.stats["fetched"] -= 1
                    self.stats["redirect_duplicates"] += 1
                    self._remove(resource)
                    continue
            fetched_finals.add(resource.final_url)

            if resource.path is not None and might_be_sitemap(resource):
                with open(resource.path, "rb") as f:
                    data = f.read(SITEMAP_MAX_BYTES + 1)
                if self._expand_sitemap(resource.final_url, data):
                    self.stats["fetched"] -= 1
                    self._remove(resource)
                    continue

            body_path = resource.path
            html_page = resource.is_html
            if resource.not_modified and known is not None:
                body_path = known.path
                html_page = media_type(known.content_type) in HTML_CONTENT_TYPES
            links = PageLinks()
            if html_page and body_path is not None and os.path.isfile(body_path):
                with open(body_path, "rb") as f:
                    links = extract_links(f.read(), resource.final_url)
            if depth < options.max_depth and not (links.nofollow and options.respect_robots_txt):
                for link in links.links:
                    self._consider(link, depth + 1)
            if links.noindex and options.respect_robots_txt:
                self.stats["noindex"] += 1
                self._remove(resource)
                if is_seed:
                    yield CrawledPage(url, depth, skipped="The page asks not to be indexed "
                                                          "(robots meta tag noindex).")
                continue
            yield CrawledPage(url, depth, resource=resource)

        self.stats["not_fetched"] = len(self._queue)
        if self._queue:
            self.warnings.append(f"Stopped after {options.max_pages} pages (max_pages); "
                                 f"{len(self._queue)} more URLs were found but not fetched.")

    @staticmethod
    def _remove(resource: FetchedResource) -> None:
        if resource.path is not None and os.path.exists(resource.path):
            os.remove(resource.path)
