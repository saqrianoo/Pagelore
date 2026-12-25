"""What the final check scores: each question's first chunks after fusion, as the
product would hand them to the reranker, for EnterpriseRAG-Bench and HotpotQA.

usage: final_work.py out.json hotpot_data hotpot_embeddings cache.pkl...

A pair is [document number, chunk start, length, window start, length, chunk id];
the window is the chunk with one neighbour on each side (rerank_neighbors: 1).
It holds the first 100 chunks at alpha 0.4 (the chosen setup) and the first 50 at
alpha 0.5 (Pagelore's defaults). HotpotQA has one chunk per document: a pair is
the paragraph's number. Pairs are sorted, which packs smaller; the first ranking
is computed again from the cache.
"""
import json
import os
import sys

import numpy as np
import psycopg
import rank
from scipy import sparse

SETUPS = ((0.4, 100), (0.5, 50))
DSN = os.environ.get("ERB_DSN", "postgresql://pagelore@127.0.0.1:5545/erb_bench")


def first_chunks(vector, keyword):
    return list(dict.fromkeys(c for alpha, depth in SETUPS
                              for c in rank.fuse(vector, keyword, alpha)[:depth]))


def enterprise(caches, parts=("dev", "extra", "test")):
    data = rank.load(*caches)
    pool = {}
    for question in (q for part in parts for q in rank.split(part)):
        found = data["found"][question]
        pool[question] = first_chunks([c for c, _ in found["vector100"]],
                                      [c for c, _ in found["keyword"][:100]])
    wanted = sorted({c for chunks in pool.values() for c in chunks})
    with psycopg.connect(DSN) as db:
        rows = db.execute(
            "select c.chunk_id, d.external_id, (c.chunk_metadata->>'char_start')::int, "
            "(c.chunk_metadata->>'char_end')::int, min((n.chunk_metadata->>'char_start')::int), "
            "max((n.chunk_metadata->>'char_end')::int) from chunks c join documents d "
            "using (document_id) join chunks n on n.document_id = c.document_id and "
            "n.chunk_index between c.chunk_index - 1 and c.chunk_index + 1 "
            "where c.chunk_id = any(%s) group by c.chunk_id, d.external_id", (wanted,)).fetchall()
    assert len(rows) == len(wanted)
    ids = sorted({r[1] for r in rows})
    number = {doc: i for i, doc in enumerate(ids)}
    place = {r[0]: [number[r[1]], r[2], r[3] - r[2], r[4], r[5] - r[4], r[0]] for r in rows}
    return {"documents": ids, "questions": {q: data["questions"][q]["question"] for q in pool},
            "pairs": {q: sorted(place[c] for c in chunks) for q, chunks in pool.items()}}


def hotpot(folder, embeddings):
    """Exact vector search and BM25 (k1 1.5, b 0.75), 100 results each."""
    corpus = [json.loads(line) for line in open(f"{folder}/corpus.jsonl")]
    questions = [json.loads(line) for line in open(f"{folder}/questions.jsonl")]
    from sklearn.feature_extraction.text import ENGLISH_STOP_WORDS, CountVectorizer
    counter = CountVectorizer(token_pattern=r"[a-z0-9]{2,}", stop_words=list(ENGLISH_STOP_WORDS))
    counts = counter.fit_transform(d["text"] for d in corpus).tocoo().astype("float32")
    length = np.bincount(counts.row, counts.data, counts.shape[0])
    seen = np.bincount(counts.col, minlength=counts.shape[1])
    idf = np.log((len(corpus) - seen + 0.5) / (seen + 0.5) + 1)
    weight = idf[counts.col] * counts.data * 2.5 / (
        counts.data + 1.5 * (0.25 + 0.75 * length[counts.row] / length.mean()))
    weights = sparse.csc_matrix((weight, (counts.row, counts.col)), counts.shape)
    asked = (counter.transform(q["query"] for q in questions) > 0).astype("float32")
    keyword_scores = (weights @ asked.T).T.toarray()
    vectors = np.load(f"{embeddings}/bge_small_corpus.npy")
    vector_scores = np.load(f"{embeddings}/bge_small_queries.npy") @ vectors.T
    pairs, lists = {}, {}
    for i, question in enumerate(questions):
        keyword = [int(d) for d in np.argsort(-keyword_scores[i], kind="stable")[:100]
                   if keyword_scores[i][d] > 0]
        vector = [int(d) for d in np.argsort(-vector_scores[i], kind="stable")[:100]]
        pairs[question["id"]] = sorted(first_chunks(vector, keyword))
        lists[question["id"]] = {"keyword": keyword, "vector": vector}
    number = {d["id"]: i for i, d in enumerate(corpus)}
    return {"size": len(corpus), "questions": {q["id"]: q["query"] for q in questions},
            "pairs": pairs, "lists": lists,
            "gold": {q["id"]: [number[t] for t in q["gold_titles"]] for q in questions}}


if __name__ == "__main__":
    work = {"erb": enterprise(sys.argv[4:]), "hotpot": hotpot(sys.argv[2], sys.argv[3])}
    json.dump(work, open(sys.argv[1], "w"))
    for name, part in work.items():
        print(name, len(part["pairs"]), "questions,", sum(map(len, part["pairs"].values())), "pairs")
