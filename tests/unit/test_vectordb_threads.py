"""Searches and writes from several threads on the backends that run embedded
(no server). Embedded Qdrant rewrites its stored vectors during a search and
has no lock of its own, so overlapping calls used to damage them."""
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from test_vectordb_with_vectors import BACKENDS, qdrant

COLLECTION = "test_threads"
THREADS = 4


class Overlap:
    """Wraps methods and counts how many of them run at the same moment."""

    def __init__(self):
        self.active = self.highest = self.calls = 0
        self._lock = threading.Lock()

    def watch(self, method):
        def watched(*args, **kwargs):
            with self._lock:
                self.active += 1
                self.calls += 1
                self.highest = max(self.highest, self.active)
            try:
                time.sleep(0.01)
                return method(*args, **kwargs)
            finally:
                with self._lock:
                    self.active -= 1
        return watched


def _vector(i: int) -> list:
    return [1.0, i / 10, (i % 7) / 10]


def _fill(store, count: int = 40):
    store.create_collection(COLLECTION, embedding_size=3)
    assert store.insert_many(COLLECTION, [{"text": str(i)} for i in range(count)],
                             [_vector(i) for i in range(count)],
                             record_ids=[str(i) for i in range(count)])


def _together(jobs):
    """Runs the jobs on THREADS threads and raises the first error."""
    with ThreadPoolExecutor(THREADS) as pool:
        return [future.result() for future in [pool.submit(job) for job in jobs]]


def test_embedded_qdrant_runs_one_call_at_a_time(tmp_path, monkeypatch):
    from qdrant_client.local.local_collection import LocalCollection

    store = qdrant(tmp_path)
    store.connect()
    try:
        _fill(store)
        overlap = Overlap()
        for name in ("query_points", "upsert", "delete"):
            monkeypatch.setattr(LocalCollection, name,
                                overlap.watch(getattr(LocalCollection, name)))
        _together(
            [lambda i=i: store.search_by_vector(COLLECTION, _vector(i), limit=3) for i in range(8)]
            + [lambda i=i: store.insert_one(COLLECTION, {"text": "new"}, _vector(i), str(100 + i))
               for i in range(4)]
            + [lambda i=i: store.delete_by_ids(COLLECTION, [str(i)]) for i in range(4)])
    finally:
        store.disconnect()
    assert overlap.calls == 16
    assert overlap.highest == 1


def test_qdrant_server_calls_are_not_held_back(monkeypatch):
    """A server handles parallel calls itself: one slow search must not block the rest."""
    from stores.vectordb.providers import QdrantDBProvider as module

    barrier = threading.Barrier(THREADS, timeout=5)

    class Server:
        def __init__(self, **kwargs):
            pass

        def collection_exists(self, collection_name):
            barrier.wait()  # passes only when all the threads are inside together
            return False

        def close(self):
            pass

    monkeypatch.setattr(module, "QdrantClient", Server)
    store = module.QdrantDBProvider(distance_method="cosine", url="http://qdrant:6333")
    store.connect()
    found = _together([lambda: store.is_collection_existed(COLLECTION)] * THREADS)
    assert found == [False] * THREADS
    store.disconnect()


@pytest.mark.parametrize("backend", BACKENDS)
def test_parallel_searches_match_one_at_a_time(tmp_path, backend):
    factory, package = backend
    pytest.importorskip(package)
    store = factory(tmp_path)
    store.connect()
    try:
        _fill(store)

        def search(i):
            return [(hit["id"], round(hit["score"], 4))
                    for hit in store.search_by_vector(COLLECTION, _vector(i), limit=5)]

        expected = [search(i) for i in range(20)]
        assert _together([lambda i=i: search(i % 20) for i in range(100)]) == expected * 5
    finally:
        store.disconnect()
