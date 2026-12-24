"""Rank cached candidates and compare rankings question by question.

Rankings are ``{question_id: [document ids, best first]}``. Same fusion and
tie-breaking as RetrievalController; checked by reproduce.py.
"""
import json
import os
import pickle
import random
import statistics

HERE = os.path.dirname(os.path.abspath(__file__))


def load(*paths):
    """The caches as one: questions of the extra set are prefixed ``x_``."""
    data = {"found": {}, "chunks": {}, "questions": {}}
    for path in paths:
        part = pickle.load(open(path, "rb"))
        prefix = "x_" if "extra" in os.path.basename(path) else ""
        data["chunks"].update(part["chunks"])
        for key in ("found", "questions"):
            data[key].update({prefix + q: v for q, v in part[key].items()})
    return data


def split(name):
    """Question ids: ``dev`` (main questions), ``extra`` or ``test``."""
    parts = json.load(open(os.path.join(HERE, "split.json")))
    return ["x_" + q for q in parts["dev_extra"]] if name == "extra" else parts[name]


def fuse(vector, keyword, alpha=0.5, k=60):
    """Chunk ids by weighted reciprocal rank fusion."""
    scores, best = {}, {}
    for hits, weight in ((vector, alpha), (keyword, 1 - alpha)):
        for rank, chunk_id in enumerate(hits, 1):
            scores[chunk_id] = scores.get(chunk_id, 0.0) + weight / (k + rank)
            best[chunk_id] = min(best.get(chunk_id, rank), rank)
    return sorted(scores, key=lambda c: (-scores[c], best[c], c))


def documents(chunk_ids, chunks):
    """The chunks' documents, each at its first chunk's place."""
    return list(dict.fromkeys(chunks[c][2] for c in chunk_ids))


def recall(docs, gold, k):
    return len(set(docs[:k]) & set(gold)) / len(set(gold))


def recalls(ranking, questions, ids, k=10):
    return [recall(ranking[q], questions[q]["expected_doc_ids"], k) for q in ids]


def interval(values, rounds=4000):
    """95% bootstrap range of the mean."""
    rng = random.Random(1)
    means = sorted(statistics.fmean(rng.choices(values, k=len(values))) for _ in range(rounds))
    return means[int(rounds * .025)], means[int(rounds * .975) - 1]


def compare(name, ranking, base, questions, ids, k=10):
    """One line: recall@k, and the paired difference with ``base``."""
    new, old = recalls(ranking, questions, ids, k), recalls(base, questions, ids, k)
    gain = [a - b for a, b in zip(new, old)]
    low, high = interval(gain)
    return (f"{name:<44}{100 * statistics.fmean(new):6.1f}  {100 * statistics.fmean(gain):+5.1f}"
            f"  ({100 * low:+.1f} to {100 * high:+.1f})"
            f"  better {sum(g > 0 for g in gain)}, worse {sum(g < 0 for g in gain)}")
