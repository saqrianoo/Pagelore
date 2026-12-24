"""Score the final check's pairs, half of them on each GPU.

usage: final_kaggle.py work.packed outdir           run everything
       final_kaggle.py work.packed outdir texts     only rebuild the texts (no GPU needed)
"""
import hashlib
import json
import lzma
import os
import pickle
import re
import subprocess
import sys
import time
import urllib.request
import zipfile

import kaggle_rerank as first_run

PARQUET = os.environ.get("HOTPOT_PARQUET", "/tmp/hotpot.parquet")
PARQUET_URL = ("https://huggingface.co/datasets/hotpotqa/hotpot_qa/resolve/refs%2Fconvert"
               "%2Fparquet/distractor/validation/0000.parquet")
TEXTS = os.environ.get("FINAL_TEXTS", "/tmp/rr/final.pkl")
GTE = first_run.MODELS["gte"]
MINILM = ("cross-encoder/ms-marco-MiniLM-L-6-v2", "233902d25c440f23af6f7d6e94d2946bac0bee0a")
# name: model, benchmark, the reranker reads the neighbours too
RUNS = {"gte.chunk": (GTE, "erb", False), "gte.neighbors": (GTE, "erb", True),
        "minilm.chunk": (MINILM, "erb", False), "gte.hotpot": (GTE, "hotpot", False),
        "minilm.hotpot": (MINILM, "hotpot", False)}


def archive_keys():
    """Every document's key, in the order kaggle_rerank.texts reads the archive."""
    keys, seen = [], {}
    for info in sorted(zipfile.ZipFile(first_run.ZIP).infolist(), key=lambda i: i.filename):
        name = re.search("(dsid_[0-9a-f]{32})__", info.filename)
        if name and not info.is_dir():
            n = seen[name[1]] = seen.get(name[1], 0) + 1
            keys.append(name[1] if n == 1 else f"{name[1]}#{n}")
    return keys


def column(values):
    """Numbers as bytes that compress well: all low bytes first, then the next."""
    import numpy as np
    return np.asarray(values, dtype="<i4").view("u1").reshape(-1, 4).T.tobytes()


def numbers(data):
    import numpy as np
    return np.frombuffer(data, "u1").reshape(4, -1).T.copy().view("<i4").ravel()


def pack(work, keys):
    """``work`` without its texts' ids: documents are positions in the archive."""
    place = {key: i for i, key in enumerate(keys)}
    columns, head = [], {}
    for name, part in work.items():
        rows = [p if isinstance(p, list) else [p] for ps in part["pairs"].values() for p in ps]
        fields = [list(f) for f in list(zip(*rows))[:5]]
        head[name] = {"questions": part["questions"], "size": part.get("size"),
                      "counts": [len(ps) for ps in part["pairs"].values()], "fields": len(fields)}
        if name == "erb":
            fields[0] = [place[part["documents"][d]] for d in fields[0]]
            fields[1] = [a - b for a, b in zip(fields[1], fields[3])]
            fields[4] = [a - b for a, b in zip(fields[4], fields[2])]
        fields[0] = [b - a for a, b in zip([0, *fields[0]], fields[0])]
        columns += [column(f) for f in fields]
    head = json.dumps(head).encode()
    return lzma.compress(len(head).to_bytes(4, "little") + head + b"".join(columns),
                         preset=9 | lzma.PRESET_EXTREME)


def unpack(data, keys):
    data = lzma.decompress(data)
    at = 4 + int.from_bytes(data[:4], "little")
    work = {}
    for name, head in json.loads(data[4:at]).items():
        size, fields = sum(head["counts"]), []
        for _ in range(head["fields"]):
            fields.append(numbers(data[at:at + 4 * size]))
            at += 4 * size
        fields = [fields[0].cumsum().tolist(), *(f.tolist() for f in fields[1:])]
        part = work[name] = {"questions": head["questions"], "size": head["size"]}
        if name == "erb":
            fields[1] = [a + b for a, b in zip(fields[1], fields[3])]
            fields[4] = [a + b for a, b in zip(fields[4], fields[2])]
            wanted = sorted({keys[i] for i in fields[0]})
            place = {key: i for i, key in enumerate(wanted)}
            fields[0], part["documents"] = [place[keys[i]] for i in fields[0]], wanted
        rows = [list(r) for r in zip(*fields)] if len(fields) > 1 else fields[0]
        part["pairs"], start = {}, 0
        for question, count in zip(head["questions"], head["counts"]):
            part["pairs"][question] = rows[start:start + count]
            start += count
    return work


def hotpot_texts(size):
    """Every paragraph of the split, the longest per title, sorted by title."""
    import pyarrow.parquet as pq
    corpus = {}
    for row in pq.read_table(PARQUET, columns=["context"]).to_pylist():
        for title, sentences in zip(row["context"]["title"], row["context"]["sentences"]):
            text = "".join(sentences)
            if title not in corpus or len(text) > len(corpus[title]):
                corpus[title] = text
    assert len(corpus) == size
    return sorted(corpus.items())


def rows(work, texts, benchmark, neighbors):
    """(question, text) of every pair, as RetrievalController._rerank builds them."""
    part = work[benchmark]
    for question, pairs in part["pairs"].items():
        for pair in pairs:
            if benchmark == "hotpot":
                title, text = texts[benchmark][pair]
            else:
                title, text = texts[benchmark][pair[0]]
                start, length = pair[3:5] if neighbors else pair[1:3]
                text = text[start:start + length]
            yield part["questions"][question], f"{title}\n\n{text}"


def worker(work, out, part):
    import numpy as np
    import torch
    from sentence_transformers import CrossEncoder

    texts = pickle.load(open(TEXTS, "rb"))
    for name, ((repo, revision), benchmark, neighbors) in RUNS.items():
        inputs = list(rows(work, texts, benchmark, neighbors))
        order = sorted(range(part, len(inputs), 2), key=lambda i: -len(inputs[i][1]))
        scores = np.full(len(inputs), np.nan, dtype="float32")
        model = CrossEncoder(repo, revision=revision, device="cuda",
                             model_kwargs={"dtype": torch.float16})
        started, at, told = time.time(), 0, 0
        while at < len(order):
            ids = order[at:at + max(2, min(256, 60000 // (len(inputs[order[at]][1]) + 300)))]
            scores[ids] = np.asarray(model.predict([inputs[i] for i in ids], batch_size=len(ids),
                                                   show_progress_bar=False)).reshape(-1)
            at += len(ids)
            if at * 5 // len(order) > told:
                told = at * 5 // len(order)
                print(f"  {name} gpu{part}: {at}/{len(order)} {time.time() - started:.0f}s",
                      flush=True)
        np.save(f"{out}/{name}.{part}.npy", scores)
        print(f"DONE {name} gpu{part}: {len(order)} pairs {time.time() - started:.0f}s nan "
              f"{int(np.isnan(scores[order]).sum())} mean {np.nanmean(scores):.3f}", flush=True)
        del model
        torch.cuda.empty_cache()


if __name__ == "__main__":
    out = sys.argv[2]
    if len(sys.argv) > 3 and sys.argv[3] != "texts":
        worker(unpack(open(sys.argv[1], "rb").read(), archive_keys()), out, int(sys.argv[3]))
        sys.exit()
    started = time.time()
    if not os.path.exists(first_run.ZIP):
        subprocess.run(["curl", "-sSfL", "--retry", "5", "-o", first_run.ZIP, first_run.URL],
                       check=True)
    if not os.path.exists(PARQUET):
        urllib.request.urlretrieve(PARQUET_URL, PARQUET)
    with open(first_run.ZIP, "rb") as file:
        assert hashlib.file_digest(file, "sha256").hexdigest() == first_run.SHA256
    work = unpack(open(sys.argv[1], "rb").read(), archive_keys())
    texts = {"erb": first_run.texts(work["erb"]), "hotpot": hotpot_texts(work["hotpot"]["size"])}
    pickle.dump(texts, open(TEXTS, "wb"))
    print("texts", {k: len(v) for k, v in texts.items()}, f"{time.time() - started:.0f}s", flush=True)
    if len(sys.argv) > 3:
        sys.exit()
    jobs = [subprocess.Popen([sys.executable, __file__, sys.argv[1], out, str(k)],
                             env={**os.environ, "CUDA_VISIBLE_DEVICES": str(k)}) for k in (0, 1)]
    print("exit codes", [j.wait() for j in jobs], f"{time.time() - started:.0f}s", flush=True)
