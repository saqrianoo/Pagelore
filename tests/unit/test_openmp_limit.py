"""The macOS OpenMP limit for FAISS and Milvus Lite (main.limit_openmp_on_macos)."""
from types import SimpleNamespace

import pytest

from main import limit_openmp_on_macos


def settings(backend, url=None):
    return SimpleNamespace(VECTOR_DB_BACKEND=backend, VECTOR_DB_URL=url)


@pytest.mark.parametrize("backend, url", [("FAISS", None), ("faiss", None), ("MILVUS", None),
                                          ("MILVUS", "")])
def test_set_for_faiss_and_milvus_lite_on_macos(backend, url):
    environ = {}
    assert limit_openmp_on_macos(settings(backend, url), environ, "darwin")
    assert environ == {"OMP_NUM_THREADS": "1"}


@pytest.mark.parametrize("backend, url, platform", [
    ("FAISS", None, "linux"),                             # only macOS
    ("MILVUS", "http://milvus:19530", "darwin"),          # a Milvus server, not Lite
    ("QDRANT", None, "darwin"),
    ("CHROMA", None, "darwin"),
])
def test_left_alone_elsewhere(backend, url, platform):
    environ = {}
    assert not limit_openmp_on_macos(settings(backend, url), environ, platform)
    assert environ == {}


def test_a_value_already_set_is_kept():
    environ = {"OMP_NUM_THREADS": "4"}
    assert not limit_openmp_on_macos(settings("FAISS"), environ, "darwin")
    assert environ == {"OMP_NUM_THREADS": "4"}
