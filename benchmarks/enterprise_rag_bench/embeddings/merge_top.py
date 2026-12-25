"""Put a new model's exact nearest chunks (kaggle_embed.py's top.npz, one or more
parts) into the caches of the ranking experiments, in place of the old vector search.

usage: merge_top.py chunk_keys.npz main.pkl extra.pkl outdir partdir...
Writes outdir/main.pkl and outdir/extra.pkl, and prints vector recall on the
development questions only.
"""
import json
import os
import pickle
import sys

import numpy as np
import psycopg

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "ranking"))
import rank  # noqa: E402

DEPTH = 500
DSN = os.environ.get("ERB_DSN", "postgresql://pagelore@127.0.0.1:5545/erb_bench")
PROJECT = int(os.environ.get("ERB_PROJECT", "2"))


def nearest(folders):
    """{question: [(score, key)], best first}: the best of all parts."""
    found, parts = {}, []
    for folder in folders:
        parts.append(json.load(open(f"{folder}/info.json"))["part"])
        top = np.load(f"{folder}/top.npz")
        for q, scores, keys in zip(json.load(open(f"{folder}/questions.json")), top["score"], top["key"]):
            found.setdefault(q, []).extend(zip(scores.tolist(), keys.tolist()))
    assert sorted(parts) == [[i + 1, len(parts)] for i in range(len(parts))], parts
    return {q: sorted(hits, reverse=True)[:DEPTH] for q, hits in found.items()}


def chunks_of(keys, path):
    """{key: [(chunk id, document id, place, external id)]}: equal texts share a key."""
    with np.load(path) as file:
        maps = {name: file[name] for name in ("key", "doc", "place", "docs")}
    rows = np.flatnonzero(np.isin(maps["key"], np.fromiter(keys, "uint64")))
    owner = {}
    for row in rows:
        owner[str(maps["docs"][maps["doc"][row]]), int(maps["place"][row])] = int(maps["key"][row])
    out = {}
    with psycopg.connect(DSN) as db:
        for chunk, document, place, name in db.execute(
                "select chunk_id, document_id, chunk_index, external_id from chunks c join documents d "
                "using (document_id) where c.project_id = %s and external_id = any(%s) order by chunk_id",
                (PROJECT, sorted({name for name, _ in owner}))):
            if (name, place) in owner:
                out.setdefault(owner[name, place], []).append((chunk, document, place, name))
    return out


if __name__ == "__main__":
    keys_path, main, extra, out, *folders = sys.argv[1:]
    top = nearest(folders)
    chunks = chunks_of({k for hits in top.values() for _, k in hits}, keys_path)
    lost = sum(k not in chunks for hits in top.values() for _, k in hits)
    print(lost, "of", sum(map(len, top.values())), "hits are not in the index")
    os.makedirs(out, exist_ok=True)
    for path, prefix in ((main, ""), (extra, "x_")):
        data = pickle.load(open(path, "rb"))
        for q, found in data["found"].items():
            hits = [(c[0], score) for score, k in top[prefix + q] for c in chunks.get(k, ())]
            found["vector"], found["vector100"] = hits[:DEPTH], hits[:100]
        data["chunks"].update({c[0]: c[1:] for same in chunks.values() for c in same})
        pickle.dump(data, open(f"{out}/{os.path.basename(path)}", "wb"))
    old, new = rank.load(main, extra), rank.load(f"{out}/main.pkl", f"{out}/extra.pkl")
    for part in ("dev", "extra"):
        ids = rank.split(part)
        for name, data in (("old", old), ("new", new)):
            ranking = {q: rank.documents([c for c, _ in data["found"][q]["vector"]], data["chunks"])
                       for q in ids}
            print(part, name, "vector recall", *(
                f"@{k} {100 * np.mean(rank.recalls(ranking, data['questions'], ids, k)):.1f}"
                for k in (1, 10, 50, 100)))
