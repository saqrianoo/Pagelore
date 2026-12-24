"""Compare rerankers from the scores of kaggle_rerank.py.

usage: evaluate.py work.json scoresdir part[,part] cache.pkl...   (part: dev, extra, test)

Every line is recall@10 and the paired difference with keyword search alone.
"top N": the reranker orders the first N documents. "+ first": its ranking is
fused with the first one (reciprocal rank fusion, equal weights).
"""
import glob
import json
import os
import sys

import numpy as np
import rank

work, data = json.load(open(sys.argv[1])), rank.load(*sys.argv[4:])
chunks, questions, found = data["chunks"], data["questions"], data["found"]
size = sum(len(pairs) for pairs in work["pairs"].values())
scores = {}
for path in sorted(glob.glob(sys.argv[2] + "/*.0.npy")):
    name = os.path.basename(path)[:-len(".0.npy")]
    if os.path.exists(f"{sys.argv[2]}/{name}.1.npy"):
        first, second = np.load(path), np.load(f"{sys.argv[2]}/{name}.1.npy")
        both = np.where(np.isnan(first), second, first)
        assert len(both) == size and not np.isnan(both).any(), name
        scores[name] = both


def reranked(values):
    """Each question's pool, best first by the reranker."""
    ranking, at = {}, 0
    for question, pairs in work["pairs"].items():
        mine = values[at:at + len(pairs)]
        at += len(pairs)
        order = np.argsort(-mine, kind="stable")
        ranking[question] = [work["documents"][pairs[i][0]] for i in order]
    return ranking


def fused(a, b, weight=0.5):
    return rank.fuse(a, b, weight)


rankings = {name: reranked(values) for name, values in scores.items()}
for part in sys.argv[3].split(","):
    ids = rank.split(part)
    keyword = {q: rank.documents([c for c, _ in found[q]["keyword"][:100]], chunks) for q in ids}
    # the first ranking in the pool's own order: the pairs are stored that way
    first = {q: [work["documents"][p[0]] for p in work["pairs"][q]] for q in ids}
    print(f"== {part}: {len(ids)} questions, keyword alone "
          f"{100 * np.mean(rank.recalls(keyword, questions, ids)):.1f}")
    print(rank.compare("hybrid, no reranker", first, keyword, questions, ids))
    for name, ranking in rankings.items():
        for depth in (20, 50, 100):
            top = {q: set(first[q][:depth]) for q in ids}
            best = {q: [d for d in ranking[q] if d in top[q]] for q in ids}
            print(rank.compare(f"{name} top {depth}", best, keyword, questions, ids))
            print(rank.compare(f"{name} top {depth} + first",
                               {q: fused(best[q], first[q][:depth]) for q in ids},
                               keyword, questions, ids))
