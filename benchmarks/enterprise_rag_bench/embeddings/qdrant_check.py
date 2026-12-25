"""Does the product's compressed Qdrant index find what the exact search found?

usage: qdrant_check.py load partdir...
       qdrant_check.py search chunk_keys.npz cachedir questions.npy partdir...
       qdrant_check.py cache chunk_keys.npz cachedir questions.npy partdir outdir

load makes the collection as the product does (QDRANT_QUANTIZATION_BITS=4) and fills
it from vectors.npy, one point per different text, its key as the id. search compares
it with the exact nearest chunks in top.npz, for several values of QDRANT_HNSW_EF, on
the development and extra questions. cache writes merge_top.py's caches again with
this search's first 100 (QDRANT_HNSW_EF=1024) as the vector results, so that the
reranked figures are those of the product. questions.npy is any part's, they are the same.
"""
import json
import multiprocessing
import os
import sys
import time
from pathlib import Path

import numpy as np
from qdrant_client import models

HERE = Path(__file__).parent
sys.path[:0] = [str(HERE.parents[2] / "src"), str(HERE.parent / "ranking"), str(HERE)]
from stores.vectordb.providers.QdrantDBProvider import QdrantDBProvider  # noqa: E402

URL, NAME, BITS = os.environ.get("ERB_QDRANT", "http://127.0.0.1:6345"), "erb_gemma2", 4
STEP = 50_000


def provider(hnsw_ef=None):
    store = QdrantDBProvider("cosine", url=URL, hnsw_ef=hnsw_ef, quantization_bits=BITS)
    store.connect()
    return store


def send(job):
    folder, at, name = job
    batch = np.asarray(np.load(f"{folder}/vectors.npy", mmap_mode="r")[at:at + STEP], "float32")
    assert np.isfinite(batch).all()
    provider().client.upload_collection(
        name, vectors=batch, ids=np.load(f"{folder}/keys.npy")[at:at + STEP].tolist(),
        batch_size=500, wait=True)
    return len(batch)


def load(folders):
    store, started, done = provider(), time.time(), 0
    client = store.client
    shapes = [np.load(f"{folder}/vectors.npy", mmap_mode="r").shape for folder in folders]
    keys = [np.load(f"{folder}/keys.npy") for folder in folders]
    assert [count for count, _ in shapes] == [len(k) for k in keys]
    assert len(np.unique(np.concatenate(keys))) == sum(map(len, keys))
    assert store.create_collection(NAME, shapes[0][1]), "the collection exists already"
    # Build the index once, after everything is in.
    client.update_collection(NAME, optimizers_config=models.OptimizersConfigDiff(indexing_threshold=0))
    jobs = [(folder, at, NAME) for folder, (count, _) in zip(folders, shapes) for at in range(0, count, STEP)]
    with multiprocessing.Pool(4) as pool:
        for count in pool.imap_unordered(send, jobs):
            done += count
            print(f"{done} of {sum(map(len, keys))}, {time.time() - started:.0f}s", flush=True)
    client.update_collection(NAME, optimizers_config=models.OptimizersConfigDiff(indexing_threshold=10_000))
    assert client.count(NAME, exact=True).count == done == sum(map(len, keys))
    print("loaded", flush=True)


def search(keys_path, caches, questions, folders):
    import merge_top
    import rank
    data = rank.load(f"{caches}/main.pkl", f"{caches}/extra.pkl")
    ids = rank.split("dev") + rank.split("extra")
    names = json.load(open(f"{folders[0]}/questions.json"))
    asked = dict(zip(names, np.load(questions).astype("float32")))
    exact = {q: [k for _, k in hits] for q, hits in merge_top.nearest(folders).items()}
    results = {"exact": {q: exact[q][:100] for q in ids}}
    for ef in (None, 256, 512, 1024, 2048):
        store = provider(ef)
        found, times = {}, []
        for q in ids:
            started = time.time()
            hits = store.client.query_points(NAME, query=asked[q].tolist(), limit=100,
                                             search_params=store.search_params).points
            times.append(time.time() - started)
            found[q] = [hit.id for hit in hits]
        results[f"ef {ef or 'default'}"] = found
        print(f"ef {ef or 'default'}: median {1000 * np.median(times):.0f} ms, "
              f"p95 {1000 * np.percentile(times, 95):.0f} ms", flush=True)
    chunks = merge_top.chunks_of({k for r in results.values() for hits in r.values() for k in hits}, keys_path)
    for label, found in results.items():
        same = [100 * np.mean([len(set(found[q][:k]) & set(exact[q][:k])) / k for q in ids]) for k in (10, 100)]
        # A chunk's row is (chunk id, document id, place, external id).
        ranking = {q: list(dict.fromkeys(c[3] for k in hits for c in chunks.get(k, ())))
                   for q, hits in found.items()}
        line = "  ".join(
            f"{part} @{k} {100 * np.mean(rank.recalls(ranking, data['questions'], rank.split(part), k)):.1f}"
            for part in ("dev", "extra") for k in (10, 100))
        print(f"{label:<12} same as exact: top 10 {same[0]:.1f}, top 100 {same[1]:.1f}   {line}")


def cache(keys_path, caches, questions, folder, out):
    import pickle

    import merge_top
    store = provider(1024)
    top = {}
    for q, vector in zip(json.load(open(f"{folder}/questions.json")), np.load(questions).astype("float32")):
        hits = store.client.query_points(NAME, query=vector.tolist(), limit=100,
                                         search_params=store.search_params).points
        top[q] = [(hit.score, hit.id) for hit in hits]
    chunks = merge_top.chunks_of({k for hits in top.values() for _, k in hits}, keys_path)
    os.makedirs(out, exist_ok=True)
    for name, prefix in (("main", ""), ("extra", "x_")):
        data = pickle.load(open(f"{caches}/{name}.pkl", "rb"))
        for q, found in data["found"].items():
            found["vector100"] = [(c[0], score) for score, k in top[prefix + q] for c in chunks.get(k, ())][:100]
            found["vector"] = found["vector100"]
        data["chunks"].update({c[0]: c[1:] for same in chunks.values() for c in same})
        pickle.dump(data, open(f"{out}/{name}.pkl", "wb"))


if __name__ == "__main__":
    if sys.argv[1] == "load":
        load(sys.argv[2:])
    elif sys.argv[1] == "cache":
        cache(*sys.argv[2:])
    else:
        search(*sys.argv[2:5], sys.argv[5:])
