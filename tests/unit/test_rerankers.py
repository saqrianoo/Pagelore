"""Rerankers: the shared interface, the factory and each provider's request
and response handling, with fake clients (no model download, no network)."""
import json
import math
import sys
from types import ModuleType, SimpleNamespace

import httpx
import numpy as np
import pytest

from fakes import make_fake_reranker
from stores.rerankers.RerankerEnums import RerankerProviderEnums as P
from stores.rerankers.RerankerInterface import RerankerError, scores_from_results
from stores.rerankers.RerankerProviderFactory import (DEFAULT_MODELS, UNSUPPORTED,
                                                      RerankerProviderFactory)
from utils.config import Settings


@pytest.fixture(autouse=True)
def no_torch(monkeypatch):
    """A stand-in ``sentence_transformers``: these tests never run a model,
    and loading torch next to faiss-cpu aborts the process on macOS (two
    OpenMP runtimes), which would crash the FAISS tests later in the run."""
    stub = ModuleType("sentence_transformers")
    stub.CrossEncoder = None
    monkeypatch.setitem(sys.modules, "sentence_transformers", stub)
    monkeypatch.delitem(sys.modules,
                        "stores.rerankers.providers.SentenceTransformersReranker",
                        raising=False)


# ------------------------- interface -------------------------

def test_rerank_orders_best_first_and_keeps_input_order_on_ties():
    reranker = make_fake_reranker(lambda q, d: {"a": 0.2, "b": 0.9, "c": 0.2, "d": 0.5}[d])
    assert reranker.rerank("q", ["a", "b", "c", "d"]) == [(1, 0.9), (3, 0.5), (0, 0.2), (2, 0.2)]
    assert reranker.rerank("q", ["a", "b", "c", "d"], top_n=2) == [(1, 0.9), (3, 0.5)]
    assert reranker.score("q", ["a", "b"]) == [0.2, 0.9]
    assert reranker.score("q", []) == []


def test_batches_follow_batch_size_and_provider_limit():
    reranker = make_fake_reranker(lambda q, d: float(len(d)), batch_size=2)
    documents = ["a", "bb", "ccc", "dddd", "eeeee"]
    assert reranker.score("q", documents) == [1.0, 2.0, 3.0, 4.0, 5.0]
    assert [len(docs) for _, docs in reranker.calls] == [2, 2, 1]
    assert make_fake_reranker(batch_size=10_000).batch_size == 50  # MAX_BATCH_SIZE


@pytest.mark.parametrize("query, documents", [
    ("", ["a"]), ("   ", ["a"]), (None, ["a"]), ("q", "a"), ("q", ["a", ""]), ("q", ["a", 3]),
])
def test_input_mistakes_are_value_errors(query, documents):
    with pytest.raises(ValueError):
        make_fake_reranker().score(query, documents)


def test_bad_arguments():
    with pytest.raises(ValueError, match="top_n"):
        make_fake_reranker().rerank("q", ["a"], top_n=0)
    with pytest.raises(ValueError, match="RERANKER_BATCH_SIZE"):
        make_fake_reranker(batch_size=0)
    with pytest.raises(ValueError, match="RERANKER_MODEL"):
        make_fake_reranker(model_name="")


@pytest.mark.parametrize("scorer, message", [
    (lambda q, d: 1 / 0, "failed: division by zero"),
    (lambda q, d: math.nan, "finite"),
    (lambda q, d: "high", "failed"),
])
def test_provider_failures_become_reranker_errors(scorer, message):
    with pytest.raises(RerankerError, match=message):
        make_fake_reranker(scorer).score("q", ["a", "b"])


def test_wrong_number_of_scores():
    reranker = make_fake_reranker()
    reranker._rerank = lambda query, documents: [1.0]
    with pytest.raises(RerankerError, match="1 scores for 2 documents"):
        reranker.score("q", ["a", "b"])


def test_scores_from_results():
    results = [{"index": 1, "relevance_score": 0.9}, SimpleNamespace(index=0, relevance_score=0.1),
               {"index": 2, "score": 0.5}]
    assert scores_from_results(results, 3) == [0.1, 0.9, 0.5]
    with pytest.raises(RerankerError, match="no score for 1 of 2"):
        scores_from_results([{"index": 0, "score": 1}], 2)
    with pytest.raises(RerankerError, match="Unexpected"):
        scores_from_results([{"index": 5, "score": 1}], 2)
    with pytest.raises(RerankerError, match="Unexpected"):
        scores_from_results([{"index": 0}], 1)


# ------------------------- factory -------------------------

def settings(**values):
    return Settings.model_construct(**values)


def create(provider, **values):
    return RerankerProviderFactory(settings(**values)).create(provider)


@pytest.mark.parametrize("provider", sorted(set(P) - set(UNSUPPORTED) - {
    P.OPENAI_COMPATIBLE, P.LOCALAI, P.LEMONADE, P.LITELLM, P.HUGGINGFACE}, key=lambda p: p.value))
def test_default_models(provider):
    reranker = create(provider.value.lower(), RERANKER_API_KEY=None if provider == P.GEMINI
                      else "key")
    assert reranker.PROVIDER == provider and reranker.model_name == DEFAULT_MODELS[provider]


@pytest.mark.parametrize("provider", sorted(UNSUPPORTED, key=lambda p: p.value))
def test_providers_without_a_rerank_api(provider):
    with pytest.raises(ValueError, match="no rerank API") as error:
        create(provider.value)
    assert "COHERE" in str(error.value) and "SENTENCE_TRANSFORMERS" in str(error.value)


def test_factory_errors():
    with pytest.raises(ValueError, match="Unknown reranker provider 'nope'"):
        create("nope")
    with pytest.raises(ValueError, match="needs RERANKER_MODEL"):
        create("OPENAI_COMPATIBLE", RERANKER_URL="http://localhost:8000/v1")
    with pytest.raises(ValueError, match="needs the server URL in RERANKER_URL"):
        create("OPENAI_COMPATIBLE", RERANKER_MODEL="bge-reranker")
    with pytest.raises(ValueError, match="needs the server URL"):
        create("HUGGINGFACE", RERANKER_MODEL="BAAI/bge-reranker-base")
    with pytest.raises(ValueError, match="needs an API key"):
        create("OPENROUTER")
    with pytest.raises(ValueError, match="not an API key"):
        create("GEMINI", RERANKER_API_KEY="key")


def test_factory_passes_settings():
    reranker = create("LOCALAI", RERANKER_MODEL="bge", RERANKER_BATCH_SIZE=7,
                      RERANKER_API_KEY="secret")
    assert (reranker.base_url, reranker.batch_size, reranker.api_key) == \
        ("http://localhost:8080/v1", 7, "secret")
    reranker = create("SENTENCE_TRANSFORMERS", RERANKER_DEVICE="cpu", RERANKER_MAX_LENGTH=256,
                      RERANKER_TRUST_REMOTE_CODE=True)
    assert (reranker.device, reranker.max_length, reranker.trust_remote_code) == \
        ("cpu", 256, True)
    reranker = create("BEDROCK", AWS_REGION="us-west-2", RERANKER_MODEL="cohere.rerank-v3-5:0")
    assert reranker.region == "us-west-2" and reranker.model_name == "cohere.rerank-v3-5:0"
    assert create("GEMINI", GOOGLE_CLOUD_PROJECT="my-project").project == "my-project"


# ------------------------- HTTP providers -------------------------

def with_transport(reranker, handler):
    reranker.client = httpx.Client(base_url=reranker.base_url,
                                   transport=httpx.MockTransport(handler))
    return reranker


def recording(response):
    seen = []

    def handler(request):
        seen.append((str(request.url), json.loads(request.content),
                     request.headers.get("authorization")))
        return httpx.Response(200, json=response) if not callable(response) else response(request)

    return seen, handler


def test_openai_compatible_rerank_request():
    seen, handler = recording({"results": [{"index": 1, "relevance_score": 0.8},
                                           {"index": 0, "relevance_score": 0.3}]})
    reranker = with_transport(create("OPENAI_COMPATIBLE", RERANKER_MODEL="bge-reranker-v2-m3",
                                     RERANKER_URL="http://vllm:8000/v1/"), handler)
    assert reranker.rerank("what", ["a", "b"]) == [(1, 0.8), (0, 0.3)]
    url, body, auth = seen[0]
    assert url == "http://vllm:8000/v1/rerank" and auth is None
    assert body == {"model": "bge-reranker-v2-m3", "query": "what", "documents": ["a", "b"],
                    "top_n": 2}


def test_named_http_providers():
    seen, handler = recording({"results": [{"index": 0, "relevance_score": 0.5}]})
    lemonade = with_transport(create("LEMONADE", RERANKER_MODEL="bge-reranker"), handler)
    lemonade.score("q", ["a"])
    assert seen[-1][0] == "http://localhost:13305/v1/reranking"

    jina = with_transport(create("JINA", RERANKER_API_KEY="jina-key"), handler)
    jina.score("q", ["a"])
    url, body, auth = seen[-1]
    assert url == "https://api.jina.ai/v1/rerank" and body["return_documents"] is False

    openrouter = create("OPENROUTER", RERANKER_API_KEY="or-key")
    openrouter.connect()
    assert openrouter.client.headers["authorization"] == "Bearer or-key"
    openrouter.disconnect()
    with_transport(openrouter, handler).score("q", ["a"])
    assert seen[-1][0] == "https://openrouter.ai/api/v1/rerank"
    assert seen[-1][1]["model"] == "cohere/rerank-v3.5"


def test_tei_rerank_request():
    seen, handler = recording([{"index": 1, "score": 0.99}, {"index": 0, "score": 0.01}])
    reranker = with_transport(create("HUGGINGFACE", RERANKER_MODEL="BAAI/bge-reranker-base",
                                     RERANKER_URL="http://tei:8080"), handler)
    assert reranker.score("q", ["a", "b"]) == [0.01, 0.99]
    url, body, _ = seen[0]
    assert url == "http://tei:8080/rerank"
    assert body == {"query": "q", "texts": ["a", "b"], "truncate": True, "raw_scores": False}
    assert reranker.batch_size == 32


def test_http_errors_are_reranker_errors():
    def failing(request):
        return httpx.Response(401, text="bad key")

    reranker = with_transport(create("JINA", RERANKER_API_KEY="k"), failing)
    with pytest.raises(RerankerError, match="HTTP 401.*bad key"):
        reranker.score("q", ["a"])

    reranker = with_transport(create("JINA", RERANKER_API_KEY="k"),
                              lambda request: httpx.Response(200, json={"detail": "?"}))
    with pytest.raises(RerankerError, match="Unexpected rerank response"):
        reranker.score("q", ["a"])

    def unreachable(request):
        raise httpx.ConnectError("refused")

    reranker = with_transport(create("LOCALAI", RERANKER_MODEL="m"), unreachable)
    with pytest.raises(RerankerError, match="refused"):
        reranker.score("q", ["a"])


# ------------------------- SDK providers -------------------------

class FakeSDK:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def rerank(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return self.response(kwargs) if callable(self.response) else self.response


def test_cohere():
    reranker = create("COHERE", RERANKER_API_KEY="k")
    reranker.client = FakeSDK(SimpleNamespace(results=[
        SimpleNamespace(index=1, relevance_score=0.7), SimpleNamespace(index=0, relevance_score=0.2)]))
    assert reranker.score("q", ["a", "b"]) == [0.2, 0.7]
    assert reranker.client.calls[0][1] == {"model": "rerank-v3.5", "query": "q",
                                           "documents": ["a", "b"], "top_n": 2}


def test_voyage():
    reranker = create("VOYAGE", RERANKER_API_KEY="k")
    reranker.client = FakeSDK(SimpleNamespace(results=[
        SimpleNamespace(index=0, relevance_score=0.4, document="a")]))
    assert reranker.score("q", ["a"]) == [0.4]
    args, kwargs = reranker.client.calls[0]
    assert args == ("q", ["a"]) and kwargs == {"model": "rerank-2.5", "truncation": True}


def test_bedrock_request_arn_and_pages():
    reranker = create("BEDROCK")
    pages = [{"results": [{"index": 2, "relevanceScore": 0.9}], "nextToken": "next"},
             {"results": [{"index": 0, "relevanceScore": 0.1},
                          {"index": 1, "relevanceScore": 0.5}]}]
    client = FakeSDK(lambda kwargs: pages[len(client.calls) - 1])
    client.meta = SimpleNamespace(region_name="us-west-2", partition="aws")
    reranker.client = client
    assert reranker.score("q", ["a", "b", "c"]) == [0.1, 0.5, 0.9]
    first, second = client.calls[0][1], client.calls[1][1]
    assert first["queries"] == [{"type": "TEXT", "textQuery": {"text": "q"}}]
    assert first["sources"][1] == {"type": "INLINE", "inlineDocumentSource": {
        "type": "TEXT", "textDocument": {"text": "b"}}}
    config = first["rerankingConfiguration"]["bedrockRerankingConfiguration"]
    assert config == {"numberOfResults": 3, "modelConfiguration": {
        "modelArn": "arn:aws:bedrock:us-west-2::foundation-model/amazon.rerank-v1:0"}}
    assert "nextToken" not in first and second["nextToken"] == "next"

    arn = "arn:aws:bedrock:eu-central-1::foundation-model/cohere.rerank-v3-5:0"
    assert create("BEDROCK", RERANKER_MODEL=arn).model_arn == arn


def test_gemini_ranking_request():
    reranker = create("GEMINI", GOOGLE_CLOUD_PROJECT="proj")
    posted = []

    class Session:
        def post(self, url, json, timeout, headers):
            posted.append((url, json, headers))
            return SimpleNamespace(ok=True, json=lambda: {"records": [
                {"id": "1", "score": 0.75}, {"id": "0"}]})  # a 0 score is omitted

    reranker.session = Session()
    assert reranker.score("q", ["a", "b"]) == [0.0, 0.75]
    url, body, headers = posted[0]
    assert url == ("https://discoveryengine.googleapis.com/v1/projects/proj/locations/global/"
                   "rankingConfigs/default_ranking_config:rank")
    assert body == {"model": "semantic-ranker-default@latest", "query": "q",
                    "records": [{"id": "0", "content": "a"}, {"id": "1", "content": "b"}],
                    "topN": 2, "ignoreRecordDetailsInResponse": True}
    assert headers == {"x-goog-user-project": "proj"}
    assert reranker.batch_size == 200


def test_sentence_transformers_scores():
    reranker = create("SENTENCE_TRANSFORMERS")
    seen = []

    def predict(pairs, **kwargs):
        seen.append((pairs, kwargs))
        return np.array([[2.5], [-1.0]])

    reranker.client = SimpleNamespace(predict=predict)
    assert reranker.score("q", ["a", "b"]) == [2.5, -1.0]
    assert seen[0][0] == [("q", "a"), ("q", "b")] and seen[0][1]["show_progress_bar"] is False

    reranker.client = SimpleNamespace(predict=lambda pairs, **kwargs: np.zeros((2, 3)))
    with pytest.raises(RerankerError, match="3 labels"):
        reranker.score("q", ["a", "b"])


def test_fastembed_scores():
    reranker = create("FASTEMBED")
    reranker.client = SimpleNamespace(
        rerank=lambda query, documents, batch_size: (float(len(d)) for d in documents))
    assert reranker.score("q", ["a", "bbb"]) == [1.0, 3.0]
