"""Fakes shared by the tests: an embedding model and a reranker that need
no download, and a PDF writer that needs no library."""
import hashlib
import re
from pathlib import Path

EMBEDDING_SIZE = 64


def hash_vector(text: str, size: int = EMBEDDING_SIZE):
    """Bag of words hashed into ``size`` buckets: texts sharing words are close."""
    vector = [0.0] * size
    for word in re.findall(r"\w+", text.lower()):
        vector[int(hashlib.md5(word.encode()).hexdigest(), 16) % size] += 1.0
    return vector if any(vector) else [1.0] + [0.0] * (size - 1)


def make_hash_embedder(model_name: str = "hash-64"):
    from stores.embeddings.EmbeddingEnums import EmbeddingProviderEnums
    from stores.embeddings.EmbeddingInterface import EmbeddingInterface

    class HashEmbed(EmbeddingInterface):
        PROVIDER = EmbeddingProviderEnums.OPENAI_COMPATIBLE

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.calls = []

        def _embed(self, texts, input_type):
            self.calls.append(list(texts))
            return [hash_vector(t) for t in texts]

    return HashEmbed(model_name=model_name)


def word_overlap(query: str, document: str) -> float:
    """Share of the query's words found in the document."""
    query_words = set(re.findall(r"\w+", query.lower()))
    document_words = set(re.findall(r"\w+", document.lower()))
    return len(query_words & document_words) / len(query_words) if query_words else 0.0


def make_fake_reranker(scorer=word_overlap, model_name: str = "fake-reranker",
                       batch_size=None):
    """A reranker scoring ``scorer(query, document)``; ``.calls`` records
    each batch as ``(query, documents)``."""
    from stores.rerankers.RerankerEnums import RerankerProviderEnums
    from stores.rerankers.RerankerInterface import RerankerInterface

    class FakeReranker(RerankerInterface):
        PROVIDER = RerankerProviderEnums.OPENAI_COMPATIBLE
        MAX_BATCH_SIZE = 50

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.calls = []

        def _rerank(self, query, documents):
            self.calls.append((query, list(documents)))
            return [scorer(query, document) for document in documents]

    return FakeReranker(model_name=model_name, batch_size=batch_size)


def write_pdf(path: Path, pages):
    """A minimal PDF with one text line per ``\\n`` on each page."""
    objects = ["<< /Type /Catalog /Pages 2 0 R >>"]
    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(len(pages)))
    objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>")
    objects.append("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    for i, text in enumerate(pages):
        stream = "".join(f"BT /F1 12 Tf 72 {720 - 16 * j} Td ({line}) Tj ET\n"
                         for j, line in enumerate(text.split("\n")) if line)
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources "
                       f"<< /Font << /F1 3 0 R >> >> /Contents {5 + 2 * i} 0 R >>")
        objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream}endstream")
    body, offsets = "%PDF-1.4\n", []
    for number, obj in enumerate(objects, 1):
        offsets.append(len(body))
        body += f"{number} 0 obj\n{obj}\nendobj\n"
    xref = len(body)
    body += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n"
    body += "".join(f"{offset:010d} 00000 n \n" for offset in offsets)
    body += (f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R /Info << /Title (Test Paper) >> "
             f">>\nstartxref\n{xref}\n%%EOF\n")
    path.write_text(body)


# ------------------------- sources -------------------------

class FakeClientError(Exception):
    """Shaped like botocore's ClientError (``.response["Error"]["Code"]``)."""

    def __init__(self, code: str):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class FakeS3:
    """The few boto3 S3 client calls ``S3Reader`` makes, over a dict
    ``{bucket: {key: bytes}}``. ETags are the md5 of the content (quoted,
    as S3 sends them)."""

    def __init__(self, buckets=None, page_size: int = 2):
        from datetime import datetime, timezone

        self.buckets = {b: dict(objects) for b, objects in (buckets or {}).items()}
        self.page_size = page_size
        self.modified = datetime(2026, 1, 1, tzinfo=timezone.utc)
        self.calls = []

    def put(self, bucket, key, data: bytes):
        self.buckets.setdefault(bucket, {})[key] = data

    def _etag(self, data: bytes) -> str:
        return f'"{hashlib.md5(data).hexdigest()}"'

    def _objects(self, bucket):
        if bucket not in self.buckets:
            raise FakeClientError("NoSuchBucket")
        return self.buckets[bucket]

    def get_paginator(self, name):
        assert name == "list_objects_v2"
        client = self

        class Paginator:
            def paginate(self, Bucket, Prefix=""):
                client.calls.append(("list", Bucket, Prefix))
                keys = sorted(k for k in client._objects(Bucket) if k.startswith(Prefix))
                for start in range(0, max(len(keys), 1), client.page_size):
                    yield {"Contents": [
                        {"Key": k, "Size": len(client.buckets[Bucket][k]),
                         "ETag": client._etag(client.buckets[Bucket][k]),
                         "LastModified": client.modified}
                        for k in keys[start:start + client.page_size]]}

        return Paginator()

    def head_object(self, Bucket, Key):
        self.calls.append(("head", Bucket, Key))
        objects = self._objects(Bucket)
        if Key not in objects:
            raise FakeClientError("404")
        data = objects[Key]
        return {"ContentLength": len(data), "ETag": self._etag(data),
                "LastModified": self.modified}

    def get_object(self, Bucket, Key):
        import io

        self.calls.append(("get", Bucket, Key))
        objects = self._objects(Bucket)
        if Key not in objects:
            raise FakeClientError("NoSuchKey")
        return {"Body": io.BytesIO(objects[Key])}


class FakeWeb:
    """A tiny website for ``httpx.MockTransport``: ``pages`` maps a URL to
    ``(content_type, body)``, ``(status, headers)`` for redirects / errors,
    or a callable taking the request. ETags (md5 of the body) are sent and
    honoured (304), and every request is recorded."""

    def __init__(self, pages=None):
        self.pages = dict(pages or {})
        self.requests = []

    def handler(self, request):
        import httpx

        url = str(request.url)
        self.requests.append((request.method, url, dict(request.headers)))
        page = self.pages.get(url)
        if callable(page):
            return page(request)
        if page is None:
            return httpx.Response(404, text="not found")
        first, second = page
        if isinstance(first, int):
            return httpx.Response(first, headers=second)
        body = second.encode() if isinstance(second, str) else second
        etag = f'"{hashlib.md5(body).hexdigest()}"'
        if request.headers.get("if-none-match") == etag:
            return httpx.Response(304, headers={"etag": etag})
        return httpx.Response(200, content=body,
                              headers={"content-type": first, "etag": etag})

    def transport(self):
        import httpx

        return httpx.MockTransport(self.handler)

    def fetched(self, url):
        return sum(1 for method, u, _ in self.requests if u == url)


def make_fake_llm(replies=("ok",), model_name: str = "fake-llm", **kwargs):
    """An LLM returning ``replies`` in turn (the last one repeats); a reply
    can be an exception to raise or an ``LLMResponse``. ``.requests``
    records each ``LLMRequest``."""
    from stores.llm.LLMEnums import LLMProviderEnums
    from stores.llm.LLMInterface import LLMInterface, LLMResponse

    class FakeLLM(LLMInterface):
        PROVIDER = LLMProviderEnums.OPENAI_COMPATIBLE

        def __init__(self, *args, **kw):
            super().__init__(*args, **kw)
            self.requests = []

        def _generate(self, request):
            self.requests.append(request)
            reply = replies[min(len(self.requests), len(replies)) - 1]
            if isinstance(reply, BaseException):
                raise reply
            if isinstance(reply, LLMResponse):
                return reply
            return LLMResponse(text=reply, model=self.model_name, finish_reason="stop",
                               input_tokens=10, output_tokens=5)

    return FakeLLM(model_name=model_name, **kwargs)
