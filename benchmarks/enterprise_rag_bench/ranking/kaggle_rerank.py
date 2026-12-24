"""Score question/document pairs with several rerankers, half of them on each GPU.

usage: rerank.py work.json outdir            run everything
       rerank.py work.json outdir texts      only rebuild the texts (no GPU needed)
"""
import hashlib
import json
import os
import pickle
import re
import subprocess
import sys
import time
import zipfile

URL = ("https://github.com/onyx-dot-app/EnterpriseRAG-Bench/releases/latest/download/"
       "all_documents.zip")
SHA256 = "9d1174928696ad08bc15f3f104739519de633c1605a4ec2034e0e3c0087bc5cd"
ZIP = os.environ.get("ERB_ZIP", "/tmp/all_documents.zip")
TEXTS = "/tmp/rr/texts.pkl"
MODELS = {
    "gte": ("Alibaba-NLP/gte-reranker-modernbert-base", "f7481e6055501a30fb19d090657df9ec1f79ab2c"),
    "bge": ("BAAI/bge-reranker-v2-m3", "953dc6f6f85a1b2dbfca4c34a2796e7dde08d41e"),
    "qwen": ("Qwen/Qwen3-Reranker-0.6B", "e61197ed45024b0ed8a2d74b80b4d909f1255473"),
    "mxbai": ("mixedbread-ai/mxbai-rerank-base-v2", "3ea9d4dffa7d12a4f366be8e275c349de9fc9865"),
}
# characters of the document around its best chunk; 0 is the chunk alone
SIZES = [0, 4000, 12000]


def texts(work):
    """Title and text of each document, the way the benchmark's ingest reads them."""
    wanted, found, seen = set(work["documents"]), {}, {}
    archive = zipfile.ZipFile(ZIP)
    for info in sorted(archive.infolist(), key=lambda i: i.filename):
        name = re.search("(dsid_[0-9a-f]{32})__", info.filename)
        if info.is_dir() or not name:
            continue
        n = seen[name[1]] = seen.get(name[1], 0) + 1
        key = name[1] if n == 1 else f"{name[1]}#{n}"
        if key in wanted:
            text = archive.read(info).decode("utf8", "replace").replace("\x00", "")
            title = re.sub(r"[\x00-\x1f/\\]+", " ", text.split("\n", 1)[0]).strip()[:180]
            text = re.sub(r"[ \t]+\n", "\n", re.sub(r"\r\n?", "\n", text))
            text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text)
            text = re.sub(r"\n{3,}", "\n\n", text).strip()
            found[key] = (title or "untitled", text)
    assert len(found) == len(wanted)
    return [found[d] for d in work["documents"]]


def passage(document, start, length, size):
    title, text = document
    if size > length:
        begin = max(0, min(start - (size - length) // 2, len(text) - size))
        return f"{title}\n{text[begin:begin + size]}"
    return f"{title}\n{text[start:start + length]}"


def worker(work, out, part):
    import numpy as np
    import torch
    from sentence_transformers import CrossEncoder

    documents = pickle.load(open(TEXTS, "rb"))
    rows = [(work["questions"][q], *pair) for q, pairs in work["pairs"].items() for pair in pairs]
    mine = list(range(part, len(rows), 2))
    for size in SIZES:
        inputs = {i: (rows[i][0], passage(documents[rows[i][1]], *rows[i][2:], size)) for i in mine}
        order = sorted(mine, key=lambda i: -len(inputs[i][1]))
        for name, (repo, revision) in MODELS.items():
            started, scores = time.time(), np.full(len(rows), np.nan, dtype="float32")
            try:
                model = CrossEncoder(repo, revision=revision, device="cuda", max_length=8192,
                                     model_kwargs={"dtype": torch.float16})
                loaded, at, told = time.time(), 0, 0
                while at < len(order):
                    batch = max(2, min(128, 60000 // (len(inputs[order[at]][1]) + 300)))
                    ids = order[at:at + batch]
                    while True:
                        try:
                            scores[ids] = np.asarray(model.predict(
                                [inputs[i] for i in ids], batch_size=batch,
                                show_progress_bar=False), dtype="float32").reshape(-1)
                            break
                        except torch.cuda.OutOfMemoryError:
                            torch.cuda.empty_cache()
                            batch = max(1, batch // 2)
                    at += len(ids)
                    if at * 5 // len(order) > told:
                        told = at * 5 // len(order)
                        print(f"  {name} {size} gpu{part}: {at}/{len(order)} "
                              f"{time.time() - loaded:.0f}s", flush=True)
                np.save(f"{out}/{name}.{size}.{part}.npy", scores)
                print(f"DONE {name} {size} gpu{part}: {len(order)} pairs {time.time() - loaded:.0f}s "
                      f"(load {loaded - started:.0f}s) nan {int(np.isnan(scores[mine]).sum())} "
                      f"mean {np.nanmean(scores[mine]):.3f}", flush=True)
                del model
            except Exception as error:
                print(f"FAILED {name} {size} gpu{part}: {type(error).__name__} {str(error)[:300]}",
                      flush=True)
            torch.cuda.empty_cache()


if __name__ == "__main__":
    work, out = json.load(open(sys.argv[1])), sys.argv[2]
    if len(sys.argv) > 3 and sys.argv[3] != "texts":
        worker(work, out, int(sys.argv[3]))
        sys.exit()
    started = time.time()
    if not os.path.exists(ZIP):
        subprocess.run(["curl", "-sSfL", "--retry", "5", "-o", ZIP + ".part", URL], check=True)
        os.rename(ZIP + ".part", ZIP)
    with open(ZIP, "rb") as file:
        assert hashlib.file_digest(file, "sha256").hexdigest() == SHA256
    documents = texts(work)
    os.makedirs(os.path.dirname(TEXTS), exist_ok=True)
    pickle.dump(documents, open(TEXTS, "wb"))
    print(f"{len(documents)} texts, {time.time() - started:.0f}s", flush=True)
    if len(sys.argv) > 3:
        sys.exit()
    jobs = [subprocess.Popen([sys.executable, __file__, sys.argv[1], out, str(k)],
                             env={**os.environ, "CUDA_VISIBLE_DEVICES": str(k)}) for k in (0, 1)]
    print("exit codes", [j.wait() for j in jobs], f"{time.time() - started:.0f}s", flush=True)
