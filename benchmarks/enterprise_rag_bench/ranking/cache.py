"""Cache every question's keyword and vector candidates, so ranking changes can
be compared without searching again.

usage: ERB_HOME=... cache.py questions.jsonl out.pkl [collection]

Keyword: the in-memory copy of Pagelore's BM25 (bmfast.py). Vector: Qdrant,
asked for 100 (what the published run used) and for 500.
"""
import json
import os
import pickle
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

HOME = os.environ["ERB_HOME"]
DSN = os.environ.get("ERB_DSN", "postgresql://pagelore@127.0.0.1:5545/erb_bench")
QDRANT = os.environ.get("ERB_QDRANT", "http://127.0.0.1:6345")
sys.path.insert(0, os.path.expanduser("~/.pagelore-bench/erb/scripts"))
import bmfast  # noqa: E402  (reads the postings in $ERB_HOME/bm)
import psycopg  # noqa: E402
from sentence_transformers import SentenceTransformer  # noqa: E402

DEPTH = 500
questions = [q for q in map(json.loads, open(sys.argv[1])) if q["expected_doc_ids"]]
collection = sys.argv[3] if len(sys.argv) > 3 else "pagelore_project_2"
terms = json.load(open(HOME + "/bm/terms.json"))["terms"]
started = time.time()
model = SentenceTransformer("BAAI/bge-small-en-v1.5")
vectors = model.encode_query([q["question"] for q in questions], normalize_embeddings=True)


def nearest(vector, limit):
    body = json.dumps({"query": vector.tolist(), "limit": limit}).encode()
    request = urllib.request.Request(f"{QDRANT}/collections/{collection}/points/query", body,
                                     {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=120) as response:
        return [(p["id"], p["score"]) for p in json.load(response)["result"]["points"]]


def search(item):
    question, vector = item
    return question["question_id"], {
        "keyword": bmfast.search(terms[question["question"]], DEPTH),
        "vector": nearest(vector, DEPTH), "vector100": nearest(vector, 100)}


with ThreadPoolExecutor(3) as pool:
    found = dict(pool.map(search, zip(questions, vectors)))
print("searched", len(found), "questions", round(time.time() - started), "s", flush=True)
ids = sorted({cid for r in found.values() for hits in r.values() for cid, _ in hits})
with psycopg.connect(DSN) as db:
    rows = db.execute(
        "select c.chunk_id, c.document_id, c.chunk_index, split_part(d.external_id, '#', 1) "
        "from chunks c join documents d using (document_id) where c.chunk_id = any(%s)",
        (ids,)).fetchall()
pickle.dump({"found": found, "chunks": {r[0]: r[1:] for r in rows},
             "questions": {q["question_id"]: q for q in questions}}, open(sys.argv[2], "wb"))
print("chunks", len(rows), "of", len(ids), round(time.time() - started), "s")
