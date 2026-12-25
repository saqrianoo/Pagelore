"""Rerank the candidates found with the new embeddings, on Kaggle's two GPUs.

EnterpriseRAG-Bench: every chunk among a question's first 100 by vector or by
keyword, so that any fusion weight can be evaluated afterwards. HotpotQA: its
paragraphs are embedded here first, then the first 100 of each fusion weight in
ALPHAS are scored. Uses ../ranking/final_kaggle.py for texts and scoring.

usage: rerank_kaggle.py work.packed outdir
"""
import json
import os
import pickle
import subprocess
import sys
import time

import final_kaggle as final
import kaggle_compare as compare
import rank

ALPHAS = (0.3, 0.4, 0.5, 0.6, 0.7)
final.RUNS = {name: final.RUNS[name]
              for name in ("gte.neighbors", "minilm.chunk", "gte.hotpot", "minilm.hotpot")}
PAIRS = "/tmp/rr/hotpot_pairs.json"


def work():
    data = final.unpack(open(sys.argv[1], "rb").read(), final.archive_keys())
    if "hotpot" not in data:
        final.RUNS = {name: run for name, run in final.RUNS.items() if run[1] == "erb"}
    elif os.path.exists(PAIRS):
        data["hotpot"]["pairs"] = json.load(open(PAIRS))
    return data


def embed(part):
    """Half of the HotpotQA paragraphs on each GPU; the questions on the first."""
    import numpy as np
    texts = pickle.load(open(final.TEXTS, "rb"))["hotpot"]
    model, (_, _, asked, prefix, *_) = compare.load("gemma2", "autocast"), compare.RUNS["gemma2"]
    np.save(f"/tmp/rr/docs{part}.npy",
            compare.encode(model, [f"{title}\n{text}" for title, text in texts[part::2]], prefix))
    if part == 0:
        np.save("/tmp/rr/asked.npy",
                compare.encode(model, list(work()["hotpot"]["questions"].values()), asked))


def candidates(part, out):
    """Each question's nearest 100 paragraphs, and the pairs to score."""
    import numpy as np
    halves = [np.load(f"/tmp/rr/docs{i}.npy") for i in (0, 1)]
    vectors = np.empty((part["size"], halves[0].shape[1]), "float32")
    vectors[0::2], vectors[1::2] = halves
    scores = np.load("/tmp/rr/asked.npy") @ vectors.T
    assert np.isfinite(scores).all()
    nearest = {q: np.argsort(-row, kind="stable")[:100].tolist() for q, row in zip(part["pairs"], scores)}
    json.dump(nearest, open(f"{out}/hotpot_vector.json", "w"))
    pairs = {q: sorted({c for a in ALPHAS for c in rank.fuse(nearest[q], keyword, a)[:100]})
             for q, keyword in part["pairs"].items()}
    json.dump(pairs, open(f"{out}/hotpot_pairs.json", "w"))
    json.dump(pairs, open(PAIRS, "w"))


def both(step):
    jobs = [subprocess.Popen([sys.executable, __file__, *sys.argv[1:3], step, str(k)],
                             env={**os.environ, "CUDA_VISIBLE_DEVICES": str(k)}) for k in (0, 1)]
    codes = [job.wait() for job in jobs]
    print(step, "exit codes", codes, flush=True)
    assert codes == [0, 0]


def main():
    out, started = sys.argv[2], time.time()
    compare.fetch(final.first_run.URL, final.first_run.ZIP)
    with open(final.first_run.ZIP, "rb") as file:
        assert final.hashlib.file_digest(file, "sha256").hexdigest() == final.first_run.SHA256
    data = work()
    texts = {"erb": final.first_run.texts(data["erb"])}
    if "hotpot" in data:
        compare.fetch(final.PARQUET_URL, final.PARQUET)
        texts["hotpot"] = final.hotpot_texts(data["hotpot"]["size"])
    pickle.dump(texts, open(final.TEXTS, "wb"))
    print("texts", {k: len(v) for k, v in texts.items()}, f"{time.time() - started:.0f}s", flush=True)
    if "hotpot" in data:
        both("embed")
        candidates(data["hotpot"], out)
    both("rerank")
    print(f"DONE {time.time() - started:.0f}s", flush=True)


if __name__ == "__main__":
    if sys.argv[3:4] == ["embed"]:
        embed(int(sys.argv[4]))
    elif sys.argv[3:4] == ["rerank"]:
        final.worker(work(), sys.argv[2], int(sys.argv[4]))
    else:
        main()
