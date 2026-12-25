"""Compare embedding models on Kaggle's two GPUs.

Three tests, each with its own small corpus:
  erb     EnterpriseRAG-Bench development questions. The corpus is the pool of hard
          negatives plus random documents, so a gold document's rank in the whole
          corpus is estimated as: pool documents above it + random ones above it,
          scaled up. For bge-small this gives the true recall@100 within about a point;
          recall@10 comes out too high (it needs 40,000 random documents).
  hotpot  HotpotQA questions, English, two gold paragraphs each.
  arabic  MIRACL Arabic questions, and `cross`: English questions, Arabic paragraphs.

usage: kaggle_compare.py work.json outdir [speed | model,model]
"""
import json
import os
import random
import re
import subprocess
import sys
import time
import urllib.request
import zipfile

ZIP = "/tmp/all_documents.zip"
ZIP_URL = ("https://github.com/onyx-dot-app/EnterpriseRAG-Bench/releases/latest/download/"
           "all_documents.zip")
ZIP_SHA = "9d1174928696ad08bc15f3f104739519de633c1605a4ec2034e0e3c0087bc5cd"
HF = "https://huggingface.co/datasets/{}/resolve/refs%2Fconvert%2Fparquet/{}/0000.parquet"
MIRACL = "mteb/MIRACLRetrievalHardNegatives"
RANDOM_DOCS, HOTPOT_DOCS, ARABIC_DOCS = 10000, 8000, 12000
HOTPOT_QUESTIONS, ARABIC_QUESTIONS = 400, 250
WEB = "Instruct: Given a web search query, retrieve relevant passages that answer the query\nQuery: "
# These GPUs have no bfloat16, and pure float16 overflows in this model.
GEMMA = ("google/embeddinggemma-2", "f9972ac22e696a105c482202646979e33e4b5a1e",
         "task: search result | query: ", "title: none | text: ", ("autocast", "float32"))
# name: model, revision, query prefix, document prefix, number formats to try, chunk characters
RUNS = {
    "bge-small": ("BAAI/bge-small-en-v1.5", "5c38ec7c405ec4b44b94cc5a9bb96e735b38267a",
                  "", "", ("float16",), 1500),
    "arctic-l-v2": ("Snowflake/snowflake-arctic-embed-l-v2.0",
                    "ac6544c8a46e00af67e330e85a9028c66b8cfd9a", "query: ", "",
                    ("float16", "float32"), 1500),
    "granite-278m": ("ibm-granite/granite-embedding-278m-multilingual",
                     "a9cb5338491faf32b73dd17b714a31821c021bbf", "", "", ("float16", "float32"), 1500),
    "e5-small": ("intfloat/multilingual-e5-small", "614241f622f53c4eeff9890bdc4f31cfecc418b3",
                 "query: ", "passage: ", ("float16", "float32"), 1500),
    "harrier-0.6b": ("microsoft/harrier-oss-v1-0.6b", "f9b9dc8d367d443f2479d27aa5d8d2850c0774ee",
                     WEB, "", ("float16", "float32"), 1500),
    "qwen3-0.6b": ("Qwen/Qwen3-Embedding-0.6B", "97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3",
                   WEB.rstrip(), "", ("float16", "float32"), 1500),
    "gemma2": (*GEMMA, 1500),
    "harrier-270m": ("microsoft/harrier-oss-v1-270m", "31de22b673913c7d658c0f03f792d77c2dcf8ebd",
                     WEB, "", ("bfloat16", "float32"), 1500),
}
LONGER = {"gemma2-2200": (*GEMMA, 2200), "gemma2-3000": (*GEMMA, 3000)}  # chunk sizes, erb only
RUNS.update(LONGER)


def fetch(url, path):
    if not os.path.exists(path):
        urllib.request.urlretrieve(url, path + ".part")
        os.rename(path + ".part", path)
    return path


def prepare(work, folder, sizes):
    """Write each test as json: questions, gold, documents (id, texts), pool ids."""
    import hashlib

    import pyarrow.parquet as pq
    fetch(ZIP_URL, ZIP)
    digest = hashlib.sha256()
    with open(ZIP, "rb") as f:
        for block in iter(lambda: f.read(1 << 24), b""):
            digest.update(block)
    assert digest.hexdigest() == ZIP_SHA, digest.hexdigest()
    import chunk_texts
    archive, names = zipfile.ZipFile(ZIP), {}
    for info in sorted(archive.infolist(), key=lambda i: i.filename):
        found = re.search("(dsid_[0-9a-f]{32})__", info.filename)
        if found and not info.is_dir():
            names.setdefault(found[1], info.filename)
    pool = [d for d in work["pool"] if d in names]
    rest = sorted(set(names) - set(pool))
    chosen = random.Random(7).sample(rest, RANDOM_DOCS)
    for size in sizes:
        docs = [[d, chunk_texts.texts(archive.read(names[d]), size)] for d in pool + chosen]
        json.dump({"questions": {q: [v["question"], v["gold"]] for q, v in work["questions"].items()},
                   "docs": docs, "pool": len(pool), "scale": len(rest) / RANDOM_DOCS},
                  open(f"{folder}/erb{size}.json", "w"))
        print("erb", size, len(docs), "documents", sum(len(t) for _, t in docs), "chunks", flush=True)

    rows = pq.read_table(fetch(HF.format("hotpotqa/hotpot_qa", "distractor/validation"),
                               "/tmp/hotpot.parquet")).to_pylist()
    texts = {}
    for row in rows:
        for title, lines in zip(row["context"]["title"], row["context"]["sentences"]):
            texts.setdefault(title, title + "\n" + "".join(lines))
    rng = random.Random(7)
    asked = rng.sample(rows, HOTPOT_QUESTIONS)
    # The questions' own distractors are the hard negatives here.
    near = {t for r in asked for t in r["context"]["title"]}
    keep = sorted(near) + rng.sample(sorted(set(texts) - near), HOTPOT_DOCS - len(near))
    json.dump({"questions": {r["id"]: [r["question"], sorted(set(r["supporting_facts"]["title"]))]
                             for r in asked}, "docs": [[t, [texts[t]]] for t in keep]},
              open(f"{folder}/hotpot.json", "w"))

    part = {n: pq.read_table(fetch(HF.format(MIRACL, f"ar-{n}/dev"), f"/tmp/ar-{n}.parquet")).to_pylist()
            for n in ("corpus", "queries", "qrels")}
    ident = lambda row: str(row.get("_id", row.get("id")))
    texts = {ident(r): ((r.get("title") or "") + "\n" + r["text"]).strip() for r in part["corpus"]}
    gold, negatives = {}, {}
    for r in part["qrels"]:
        (gold if r["score"] > 0 else negatives).setdefault(str(r["query-id"]), []).append(str(r["corpus-id"]))
    asked = rng.sample([r for r in part["queries"] if gold.get(ident(r))], ARABIC_QUESTIONS)
    near = {d for r in asked for d in gold[ident(r)] + negatives.get(ident(r), []) if d in texts}
    keep = sorted(near) + rng.sample(sorted(set(texts) - near), ARABIC_DOCS - len(near))
    json.dump({"questions": {ident(r): [r["text"], gold[ident(r)]] for r in asked},
               "docs": [[d, [texts[d]]] for d in keep]}, open(f"{folder}/arabic.json", "w"))

    english, arabic = ({r["id"]: r for r in pq.read_table(
        fetch(HF.format("google/xquad", f"xquad.{x}/validation"), f"/tmp/xquad.{x}.parquet")).to_pylist()}
        for x in ("en", "ar"))
    keep = sorted({r["context"] for r in arabic.values()})
    place = {t: str(i) for i, t in enumerate(keep)}
    json.dump({"questions": {i: [english[i]["question"], [place[arabic[i]["context"]]]] for i in english},
               "docs": [[place[t], [t]] for t in keep]}, open(f"{folder}/cross.json", "w"))


def load(name, dtype):
    import torch
    from sentence_transformers import SentenceTransformer
    model, revision = RUNS[name][:2]
    extra = {"config_kwargs": {"vision_config": None, "audio_config": None}} if "gemma-2" in model else {}
    auto = dtype == "autocast"  # float32 weights, matrix products in float16
    model = SentenceTransformer(model, revision=revision, device="cuda",
                                model_kwargs={"dtype": getattr(torch, "float32" if auto else dtype)},
                                **extra)
    model.autocast = auto
    model.max_seq_length = min(model.max_seq_length or 1024, 1024)
    return model


def encode(model, texts, prefix, batch=64):
    import numpy as np
    import torch
    with torch.autocast("cuda", dtype=torch.float16, enabled=model.autocast):
        vectors = model.encode([prefix + t for t in texts], prompt="", batch_size=batch,
                               convert_to_numpy=True, show_progress_bar=False).astype("float32")
    return vectors / np.linalg.norm(vectors, axis=1, keepdims=True)


def pick(name, sample):
    """The fastest number format whose vectors agree with float32."""
    import numpy as np
    import torch
    _, _, _, prefix, formats, _ = RUNS[name]
    exact, best = None, None
    for dtype in dict.fromkeys(("float32", *formats)):
        model = load(name, dtype)
        encode(model, sample[:64], prefix)
        start = time.time()
        vectors = encode(model, sample, prefix)
        rate = len(sample) / (time.time() - start)
        exact = vectors if exact is None else exact
        same = float((vectors * exact).sum(1).min())
        print(f"{name} {dtype}: {rate:.0f} chunks/s, lowest agreement {same:.4f}", flush=True)
        if np.isfinite(vectors).all() and same > .995 and (best is None or rate > best[0]):
            best = rate, dtype
        del model
        torch.cuda.empty_cache()
    return best


def ranks(questions, docs, qv, dv, owner, pool=None, scale=1.0):
    """For each question, how many documents are above each gold one."""
    import numpy as np
    import torch
    place = {d: i for i, (d, _) in enumerate(docs)}
    owner = torch.tensor(owner, device="cuda")
    dv, out = torch.tensor(dv, device="cuda"), []
    for vector, (_, gold) in zip(torch.tensor(qv, device="cuda"), questions.values()):
        best = torch.full((len(docs),), -9., device="cuda").scatter_reduce(0, owner, dv @ vector, "amax")
        row = []
        for g in gold:
            if g not in place:
                row.append(10 ** 6)
                continue
            above = best > best[place[g]]
            row.append(int(above.sum()) if pool is None else
                       round(int(above[:pool].sum()) + scale * int(above[pool:].sum())))
        out.append(row)
    return out


def recall(rows, k=10):
    return 100 * sum(sum(r < k for r in row) / len(row) for row in rows) / len(rows)


def run(name, folder, out, speed):
    import numpy as np
    start, result = time.time(), {}
    size = RUNS[name][5]
    sample = [t for _, ts in json.load(open(f"{folder}/erb{size}.json"))["docs"] for t in ts]
    rate, dtype = pick(name, random.Random(1).sample(sample, 512))
    print(f"{name}: {dtype}, {len(sample)} chunks need {len(sample) / rate / 60:.0f} min", flush=True)
    if speed and name != "bge-small":  # the small one also tests the rest of the script
        return
    model = load(name, dtype)
    for test in (f"erb{size}", *(() if name in LONGER else ("hotpot", "arabic", "cross"))):
        data = json.load(open(f"{folder}/{test}.json"))
        texts = [t for _, ts in data["docs"] for t in ts]
        owner = [i for i, (_, ts) in enumerate(data["docs"]) for _ in ts]
        begin = time.time()
        dv = encode(model, texts, RUNS[name][3])
        qv = encode(model, [q for q, _ in data["questions"].values()], RUNS[name][2])
        assert np.isfinite(dv).all() and np.isfinite(qv).all()
        for dims in [d for d in (dv.shape[1], 1024, 768, 512, 256) if d <= dv.shape[1]]:
            if f"{test}@{dims}" in result:
                continue
            cut = [v[:, :dims] / np.linalg.norm(v[:, :dims], axis=1, keepdims=True) for v in (dv, qv)]
            rows = ranks(data["questions"], data["docs"], cut[1], cut[0], owner,
                         data.get("pool"), data.get("scale", 1.0))
            result[f"{test}@{dims}"] = rows
            print(f"RESULT {name} {test} dims {dims}: recall@10 {recall(rows):.1f} "
                  f"@50 {recall(rows, 50):.1f} @100 {recall(rows, 100):.1f} @1 {recall(rows, 1):.1f}",
                  flush=True)
        print(f"{name} {test}: {len(texts)} chunks, {len(texts) / (time.time() - begin):.0f}/s", flush=True)
        json.dump(result, open(f"{out}/{name}.json", "w"))
    print(f"FINISHED {name} {time.time() - start:.0f}s", flush=True)


def main():
    work, out, speed = sys.argv[1], sys.argv[2], sys.argv[3:] == ["speed"]
    names = sys.argv[3].split(",") if sys.argv[3:] and not speed else [n for n in RUNS if n not in LONGER]
    folder = "/tmp/emb/data"
    os.makedirs(folder, exist_ok=True)
    prepare(json.load(open(work)), folder, sorted({RUNS[n][5] for n in names}))
    waiting, busy, failed = names, {}, []
    while waiting or busy:
        for gpu in range(2):
            if gpu not in busy and waiting:
                name = waiting.pop(0)
                busy[gpu] = name, subprocess.Popen(
                    [sys.executable, __file__, "one", name, folder, out, str(int(speed))],
                    env={**os.environ, "CUDA_VISIBLE_DEVICES": str(gpu)})
        time.sleep(3)
        for gpu, (name, process) in list(busy.items()):
            if process.poll() is not None:
                failed += [name] if process.returncode else []
                del busy[gpu]
    print("DONE, failed:", failed, flush=True)


if __name__ == "__main__":
    if sys.argv[1] == "one":
        run(*sys.argv[2:5], sys.argv[5] == "1")
    else:
        main()
