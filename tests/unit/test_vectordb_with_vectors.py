"""search_by_vector(with_vectors=...) on the backends that run embedded
(no server). Skipped for a backend whose package is not installed."""
import importlib
import math
from types import SimpleNamespace

import pytest


def qdrant(tmp_path):
    from stores.vectordb.providers.QdrantDBProvider import QdrantDBProvider
    return QdrantDBProvider(distance_method="cosine", db_path=str(tmp_path / "qdrant"))


def chroma(tmp_path):
    from stores.vectordb.providers.ChromaDBProvider import ChromaDBProvider
    return ChromaDBProvider(distance_method="cosine", db_path=str(tmp_path / "chroma"))


def lancedb(tmp_path):
    from stores.vectordb.providers.LanceDBProvider import LanceDBProvider
    return LanceDBProvider(distance_method="cosine", uri=str(tmp_path / "lancedb"))


def faiss(tmp_path):
    from stores.vectordb.providers.FaissDBProvider import FaissDBProvider
    return FaissDBProvider(distance_method="cosine", db_path=str(tmp_path / "faiss"))


def milvus(tmp_path):
    from stores.vectordb.providers.MilvusDBProvider import MilvusDBProvider
    return MilvusDBProvider(distance_method="cosine", uri=str(tmp_path / "milvus.db"))


BACKENDS = [
    pytest.param((qdrant, "qdrant_client"), id="qdrant"),
    pytest.param((chroma, "chromadb"), id="chroma"),
    pytest.param((lancedb, "lancedb"), id="lancedb"),
    pytest.param((faiss, "faiss"), id="faiss"),
    pytest.param((milvus, "milvus_lite"), id="milvus-lite"),
]

VECTORS = {1: [1.0, 0.0, 0.0, 0.0], 2: [0.8, 0.6, 0.0, 0.0], 3: [0.0, 0.0, 1.0, 0.0]}


def cosine(a, b):
    dot = sum(x * y for x, y in zip(a, b))
    return dot / (math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b)))


@pytest.fixture(params=BACKENDS)
def store(request, tmp_path):
    factory, package = request.param
    try:
        importlib.import_module(package)
    except Exception:
        pytest.skip(f"{package} is not installed")
    client = factory(tmp_path)
    client.connect()
    client.create_collection("test_vectors", embedding_size=4)
    records = [{"project_id": 1, "document_id": record_id, "text": f"record {record_id}"}
               for record_id in VECTORS]
    client.insert_many("test_vectors", records, list(VECTORS.values()),
                       record_ids=list(VECTORS))
    yield client
    client.disconnect()


def test_search_without_vectors(store):
    results = store.search_by_vector("test_vectors", [1.0, 0.1, 0.0, 0.0], limit=3)
    assert [r["id"] for r in results] == ["1", "2", "3"]
    assert all("vector" not in r for r in results)


def test_search_with_vectors_returns_the_stored_vectors(store):
    plain = store.search_by_vector("test_vectors", [1.0, 0.1, 0.0, 0.0], limit=3)
    results = store.search_by_vector("test_vectors", [1.0, 0.1, 0.0, 0.0], limit=3,
                                     with_vectors=True)
    assert [r["id"] for r in results] == [r["id"] for r in plain]
    for with_vector, without in zip(results, plain):
        assert with_vector["score"] == pytest.approx(without["score"], abs=1e-5)
        stored = with_vector["vector"]
        assert len(stored) == 4
        # Some backends store normalized vectors for cosine: compare directions.
        assert cosine(stored, VECTORS[int(with_vector["id"])]) == pytest.approx(1.0, abs=1e-5)


def test_search_with_vectors_and_filters(store):
    results = store.search_by_vector("test_vectors", [1.0, 0.0, 0.0, 0.0], limit=3,
                                     filters={"document_id": [2, 3]}, with_vectors=True)
    assert sorted(r["id"] for r in results) == ["2", "3"]
    assert all(r["vector"] is not None for r in results)


def test_search_missing_collection(store):
    assert store.search_by_vector("no_such_collection", [1.0, 0, 0, 0], with_vectors=True) is None


def test_qdrant_hnsw_ef(tmp_path):
    from stores.vectordb.providers.QdrantDBProvider import QdrantDBProvider

    class Client:
        def collection_exists(self, collection_name):
            return True

        def query_points(self, **kwargs):
            self.kwargs = kwargs
            return SimpleNamespace(points=[])

    for hnsw_ef in (None, 256):
        store = QdrantDBProvider("cosine", url="http://qdrant.test", hnsw_ef=hnsw_ef)
        store.client = Client()
        assert store.search_by_vector("c", [1.0], limit=3) == []
        params = store.client.kwargs["search_params"]
        assert (params and params.hnsw_ef) == hnsw_ef
    with pytest.raises(ValueError, match="QDRANT_HNSW_EF"):
        QdrantDBProvider("cosine", url="http://qdrant.test", hnsw_ef=0)


def test_qdrant_quantization():
    from stores.vectordb.providers.QdrantDBProvider import QdrantDBProvider

    class Client:
        def collection_exists(self, collection_name):
            return False

        def create_payload_index(self, **kwargs):
            pass

        def create_collection(self, **kwargs):
            self.vectors = kwargs["vectors_config"]

    for bits in (None, 1, 2, 4, 8):
        store = QdrantDBProvider("cosine", url="http://qdrant.test", quantization_bits=bits)
        store.client = Client()
        assert store.create_collection("c", 4)
        vectors = store.client.vectors
        if bits is None:
            assert vectors.quantization_config is None and store.search_params is None
            continue
        # Compressed in memory, originals on disk and used for the final order.
        assert vectors.on_disk and vectors.quantization_config.turbo.always_ram
        assert vectors.quantization_config.turbo.bits == f"bits{bits}"
        assert store.search_params.quantization.rescore
        assert store.search_params.quantization.oversampling > 1
    with pytest.raises(ValueError, match="QDRANT_QUANTIZATION_BITS"):
        QdrantDBProvider("cosine", url="http://qdrant.test", quantization_bits=3)
