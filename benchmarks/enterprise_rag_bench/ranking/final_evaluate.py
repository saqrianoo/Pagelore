"""The final check: the setups chosen on the development questions, on one part.

usage: final_evaluate.py final.json scoresdir publisheddir part cache.pkl...
       (part: dev, extra, test or hotpot; test is scored once, after the choices)

Every line is recall@10 and its paired difference with keyword search alone.
"published" are the rankings of the first run (erb.*.k10.jsonl).
"""
import json
import os
import sys

import numpy as np
import rank


def scores(name, size):
    first, second = (np.load(f"{sys.argv[2]}/{name}.{part}.npy") for part in (0, 1))
    both = np.where(np.isnan(first), second, first)
    assert len(both) == size and not np.isnan(both).any(), name
    return both


def reranked(part, values, document, candidates):
    """Documents by their best chunk among the question's ``candidates``."""
    ranking, at = {}, 0
    for question, pairs in part["pairs"].items():
        mine = dict(zip(map(str, pairs), values[at:at + len(pairs)]))
        at += len(pairs)
        kept = candidates(question, pairs)
        order = sorted(range(len(kept)), key=lambda i: (-mine[str(kept[i])], i))
        ranking[question] = list(dict.fromkeys(document(kept[i]) for i in order))
    return ranking


def lines(part, runs, document, lists, ids, questions, keyword, more):
    size = sum(map(len, part["pairs"].values()))

    def key(pair):
        return pair[5] if isinstance(pair, list) else pair

    def first(alpha, depth):
        def candidates(question, pairs):
            place = {key(p): p for p in pairs}
            return [place[c] for c in rank.fuse(*lists(question), alpha)[:depth]]
        return candidates

    print(f"{len(ids)} questions, keyword alone "
          f"{100 * np.mean(rank.recalls(keyword, questions, ids)):.1f}")
    rankings = dict(more)
    for label, name, alpha, depth in runs:
        rankings[label] = reranked(part, scores(name, size), document, first(alpha, depth))
    for label, ranking in rankings.items():
        print(rank.compare(label, ranking, keyword, questions, ids))
    return rankings


if __name__ == "__main__":
    work, which = json.load(open(sys.argv[1])), sys.argv[4]
    if which == "hotpot":
        part = work["hotpot"]
        lists = part["lists"]
        questions = {q: {"expected_doc_ids": gold} for q, gold in part["gold"].items()}
        rankings = lines(
            part, [("MiniLM, defaults", "minilm.hotpot", 0.5, 50),
                   ("gte, 50 candidates", "gte.hotpot", 0.5, 50),
                   ("gte, 100 candidates, alpha 0.4", "gte.hotpot", 0.4, 100)],
            lambda p: p, lambda q: (lists[q]["vector"], lists[q]["keyword"]),
            list(part["pairs"]), questions, {q: r["keyword"] for q, r in lists.items()},
            {"vector": {q: r["vector"] for q, r in lists.items()},
             "hybrid, alpha 0.5": {q: rank.fuse(r["vector"], r["keyword"]) for q, r in lists.items()}})
        base, ids = rankings["MiniLM, defaults"], list(part["pairs"])
        best = "gte, 100 candidates, alpha 0.4"
    else:
        part, data, ids = work["erb"], rank.load(*sys.argv[5:]), rank.split(which)
        found, chunks, questions = data["found"], data["chunks"], data["questions"]

        def lists(q):
            return [c for c, _ in found[q]["vector100"]], [c for c, _ in found[q]["keyword"][:100]]
        more = {}
        for name in ("vector", "hybrid", "hybrid_rerank"):
            path = f"{sys.argv[3]}/erb.{name}.k10.jsonl"
            if which != "extra" and os.path.exists(path):
                rows = map(json.loads, open(path))
                more["published " + name] = {r["question_id"]: r["document_ids"] for r in rows}
        rankings = lines(
            part, [("MiniLM with title, defaults", "minilm.chunk", 0.5, 50),
                   ("gte, 50 candidates, alpha 0.5", "gte.chunk", 0.5, 50),
                   ("gte, 100 candidates, alpha 0.4", "gte.chunk", 0.4, 100),
                   ("the same, neighbors 1 (chosen)", "gte.neighbors", 0.4, 100)],
            lambda p: chunks[p[5]][2], lists, ids, questions,
            {q: rank.documents(lists(q)[1], chunks) for q in found}, more)
        best = "the same, neighbors 1 (chosen)"
        base = rankings["gte, 100 candidates, alpha 0.4"]
        print("chosen, against gte without neighbors:")
        print(rank.compare(best, rankings[best], base, questions, ids))
        base = more.get("published hybrid_rerank", rankings["MiniLM with title, defaults"])
    print("chosen, against the hybrid + MiniLM setup:")
    print(rank.compare(best, rankings[best], base, questions, ids))
