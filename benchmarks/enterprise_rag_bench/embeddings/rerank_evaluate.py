"""Recall@10 of the new embeddings with the rerankers, from rerank_kaggle.py's scores.

usage: rerank_evaluate.py work.json scoresdir part[,part] cache.pkl...
       rerank_evaluate.py work.json scoresdir hotpot final.json

work.json is rerank_pack.py's output, the caches are merge_top.py's. A grid of
fusion weight (alpha) by number of candidates reranked, then paired differences
with the hybrid search alone at alpha 0.5. With parts "test", which is scored
once, only the setup in CHOSEN is printed. Several parts are pooled, with one
line each as well.
"""
import json
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "ranking"))
import numpy as np  # noqa: E402
import rank  # noqa: E402

ALPHAS, DEPTHS = (0.3, 0.4, 0.5, 0.6, 0.7), (50, 100, 200)
CHOSEN = ("gte.neighbors", 0.4, 100)  # set before the test questions were scored


def scores(name, pairs):
    """{question: {chunk id: score}}; each GPU's file has the other's pairs as NaN."""
    first, second = (np.load(f"{sys.argv[2]}/{name}.{half}.npy") for half in (0, 1))
    both = np.where(np.isnan(first), second, first)
    assert len(both) == sum(map(len, pairs.values())) and not np.isnan(both).any(), name
    found, at = {}, 0
    for question, chunks in pairs.items():
        found[question] = dict(zip(chunks, both[at:at + len(chunks)].tolist()))
        at += len(chunks)
    return found


def reranked(values, lists, document, alpha, depth):
    ranking = {}
    for question, mine in values.items():
        kept = rank.fuse(*lists[question], alpha)[:depth]
        order = sorted(range(len(kept)), key=lambda i: (-mine[kept[i]], i))
        ranking[question] = list(dict.fromkeys(document(kept[i]) for i in order))
    return ranking


def unranked(lists, document, alpha):
    return {q: list(dict.fromkeys(map(document, rank.fuse(*pair, alpha)))) for q, pair in lists.items()}


def report(runs, lists, document, questions, groups, depths):
    ids = [q for group in groups.values() for q in group]
    base = unranked(lists, document, 0.5)
    rankings = {("vector alone", 1, 0): {q: list(dict.fromkeys(map(document, v))) for q, (v, _) in lists.items()},
                ("keyword alone", 0, 0): {q: list(dict.fromkeys(map(document, k))) for q, (_, k) in lists.items()},
                **{("hybrid", a, 0): unranked(lists, document, a) for a in ALPHAS}}
    for name, values in runs.items():
        for alpha in ALPHAS:
            for depth in depths:
                rankings[name, alpha, depth] = reranked(values, lists, document, alpha, depth)
    if "test" in groups:
        keep = {CHOSEN, ("vector alone", 1, 0), ("keyword alone", 0, 0), ("hybrid", 0.5, 0)}
        rankings = {key: value for key, value in rankings.items() if key in keep}
        assert CHOSEN in rankings
    for (name, alpha, depth), ranking in rankings.items():
        each = "  ".join(f"{group} {100 * statistics.fmean(rank.recalls(ranking, questions, members)):.1f}"
                         for group, members in groups.items())
        label = f"{name}, alpha {alpha}" + (f", {depth} candidates" if depth else "")
        print(rank.compare(label, ranking, base, questions, ids), " ", each)


if __name__ == "__main__":
    work, which = json.load(open(sys.argv[1])), sys.argv[3]
    if which == "hotpot":
        gold = work["hotpot"]["gold"]
        nearest = json.load(open(f"{sys.argv[2]}/hotpot_vector.json"))
        pairs = json.load(open(f"{sys.argv[2]}/hotpot_pairs.json"))
        old = json.load(open(sys.argv[4]))["hotpot"]["lists"]
        assert list(pairs) == list(nearest) == list(gold)
        report({name: scores(name, pairs) for name in ("gte.hotpot", "minilm.hotpot")},
               {q: (nearest[q], old[q]["keyword"]) for q in gold}, lambda c: c,
               {q: {"expected_doc_ids": g} for q, g in gold.items()}, {"hotpot": list(gold)}, (50, 100))
    else:
        data = rank.load(*sys.argv[4:])
        groups = {part: rank.split(part) for part in which.split(",")}
        pairs = {q: [p[5] for p in ps] for q, ps in work["erb"]["pairs"].items()}
        assert set(pairs) == {q for group in groups.values() for q in group}
        report({name: scores(name, pairs) for name in ("gte.neighbors", "minilm.chunk")},
               {q: ([c for c, _ in data["found"][q]["vector100"]],
                    [c for c, _ in data["found"][q]["keyword"][:100]]) for q in pairs},
               lambda c: data["chunks"][c][2], data["questions"], groups, DEPTHS)
