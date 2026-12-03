"""Personalized PageRank with numpy only (no scipy / igraph): power
iteration over an edge list."""
from typing import Sequence

import numpy as np


def personalized_pagerank(node_count: int, sources: Sequence[int], targets: Sequence[int],
                          weights: Sequence[float], personalization: Sequence[float],
                          damping: float = 0.5, max_iter: int = 100,
                          tol: float = 1e-9) -> np.ndarray:
    """Scores (summing to 1) of a random walk over the undirected weighted
    graph that, at each step, follows an edge with probability ``damping``
    (in proportion to its weight) or jumps back to a node drawn from
    ``personalization``. Nodes without edges send their score back to the
    personalization. Zeros when the personalization is all zero."""
    p = np.asarray(personalization, dtype=float)
    if node_count == 0 or p.sum() <= 0:
        return np.zeros(node_count)
    p = p / p.sum()
    s = np.asarray(sources, dtype=np.int64)
    t = np.asarray(targets, dtype=np.int64)
    w = np.asarray(weights, dtype=float)
    src = np.concatenate([s, t])
    dst = np.concatenate([t, s])
    w = np.concatenate([w, w])
    out = np.bincount(src, weights=w, minlength=node_count)
    dangling = out <= 0
    safe_out = np.where(dangling, 1.0, out)
    scores = p.copy()
    for _ in range(max_iter):
        share = np.where(dangling, 0.0, scores / safe_out)
        spread = np.bincount(dst, weights=share[src] * w, minlength=node_count)
        lost = scores[dangling].sum()
        updated = (1.0 - damping) * p + damping * (spread + lost * p)
        if np.abs(updated - scores).sum() < tol:
            scores = updated
            break
        scores = updated
    return scores
