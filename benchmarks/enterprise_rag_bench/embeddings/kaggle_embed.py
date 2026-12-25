"""Embed the whole benchmark with one model of kaggle_compare.py, half on each GPU,
and rank every question's documents exactly.

usage: kaggle_embed.py questions.json outdir model [part/parts] [document limit]
A session lasts 12 hours at most: 2/3 embeds the second third of the chunks.
Writes keys.npy (hash of each chunk's text, sorted), vectors.npy (float16, same
order), questions.npy + questions.json (ids in order), top.npz (exact nearest
500 chunks of each question: scores and keys, so parts can be merged) and info.json.
"""
import functools
import hashlib
import json
import multiprocessing
import os
import random
import re
import subprocess
import sys
import time
import zipfile

import chunk_texts
import kaggle_compare as compare

WORK = "/tmp/emb/full"
PIECE = 20000


def key(text):
    return hashlib.blake2b(text.encode("utf8", "surrogatepass"), digest_size=8).digest()


@functools.lru_cache
def archive():
    """Opened once in each process: reading the list of 512,000 files takes seconds."""
    return zipfile.ZipFile(compare.ZIP)


def split(names):
    return [t for n in names for t in chunk_texts.texts(archive().read(n), SIZE)]


def chunks(limit, part, parts):
    names = sorted(i.filename for i in zipfile.ZipFile(compare.ZIP).infolist()
                   if not i.is_dir() and re.search("dsid_[0-9a-f]{32}__", i.filename))
    random.Random(7).shuffle(names)
    names = names[:limit or None]
    seen, kept, files = set(), 0, [open(f"{WORK}/shard{g}.jsonl", "w") for g in range(2)]
    with multiprocessing.get_context("fork").Pool() as pool:
        for texts in pool.imap(split, [names[i:i + 200] for i in range(0, len(names), 200)]):
            for text in texts:
                k = key(text)
                if k not in seen:
                    seen.add(k)
                    if int.from_bytes(k, "big") % parts == part - 1:
                        kept += 1
                        files[kept % 2].write(json.dumps([k.hex(), text]) + "\n")
    for file in files:
        file.close()
    print(len(names), "documents,", len(seen), "different chunks,", kept, "in this part", flush=True)


def embed(name, shard):
    import numpy as np
    keys, texts = [], []
    for line in open(f"{WORK}/shard{shard}.jsonl"):
        k, text = json.loads(line)
        keys.append(bytes.fromhex(k))
        texts.append(text)
    _, dtype = compare.pick(name, random.Random(1).sample(texts, 512))
    model, prefix = compare.load(name, dtype), compare.RUNS[name][3]
    # Longest first: the slowest and largest batches show their problems at once.
    order = sorted(range(len(texts)), key=lambda i: -len(texts[i]))
    vectors, start = None, time.time()
    for at in range(0, len(order), PIECE):
        part = order[at:at + PIECE]
        done = compare.encode(model, [texts[i] for i in part], prefix)
        assert np.isfinite(done).all()
        if vectors is None:
            vectors = np.zeros((len(texts), done.shape[1]), "float16")
        vectors[part] = done
        spent = time.time() - start
        print(f"gpu{shard} {at + len(part)}/{len(order)}, {(at + len(part)) / spent:.0f}/s, "
              f"{spent / 60:.0f} min", flush=True)
    np.save(f"{WORK}/keys{shard}.npy", np.frombuffer(b"".join(keys), ">u8").astype("<u8"))
    np.save(f"{WORK}/vectors{shard}.npy", vectors)


def rank(name, questions, out):
    """Exact search on one GPU, piece by piece."""
    import numpy as np
    import torch
    ids = sorted(questions)
    model = compare.load(name, "float32")
    asked = compare.encode(model, [questions[i] for i in ids], compare.RUNS[name][2])
    np.save(f"{out}/questions.npy", asked)
    json.dump(ids, open(f"{out}/questions.json", "w"))
    asked = torch.tensor(asked, device="cuda")
    vectors, best = np.load(f"{out}/vectors.npy", mmap_mode="r"), None
    for at in range(0, len(vectors), 100000):
        part = torch.tensor(np.asarray(vectors[at:at + 100000], "float32"), device="cuda")
        part = part / part.norm(dim=1, keepdim=True)
        scores = asked @ part.T
        places = torch.arange(at, at + len(part), device="cuda").expand(len(ids), -1)
        if best is not None:
            scores, places = torch.cat([best[0], scores], 1), torch.cat([best[1], places], 1)
        top = scores.topk(min(500, scores.shape[1]), dim=1)
        best = top.values, places.gather(1, top.indices)
    np.savez(f"{out}/top.npz", score=best[0].cpu().numpy(),
             key=np.load(f"{out}/keys.npy")[best[1].cpu().numpy()])


def main():
    import numpy as np
    questions, out, name = json.load(open(sys.argv[1])), sys.argv[2], sys.argv[3]
    part, parts = map(int, sys.argv[4].split("/")) if len(sys.argv) > 4 else (1, 1)
    limit, start = int(sys.argv[5]) if len(sys.argv) > 5 else 0, time.time()
    os.makedirs(WORK, exist_ok=True)
    compare.fetch(compare.ZIP_URL, compare.ZIP)
    digest = hashlib.sha256()
    with open(compare.ZIP, "rb") as f:
        for block in iter(lambda: f.read(1 << 24), b""):
            digest.update(block)
    assert digest.hexdigest() == compare.ZIP_SHA, digest.hexdigest()
    chunks(limit, part, parts)
    running = [subprocess.Popen([sys.executable, __file__, "embed", name, str(g)],
                                env={**os.environ, "CUDA_VISIBLE_DEVICES": str(g)}) for g in range(2)]
    assert [p.wait() for p in running] == [0, 0]
    keys = np.concatenate([np.load(f"{WORK}/keys{g}.npy") for g in range(2)])
    vectors = np.concatenate([np.load(f"{WORK}/vectors{g}.npy") for g in range(2)])
    order = np.argsort(keys)
    np.save(f"{out}/keys.npy", keys[order])
    np.save(f"{out}/vectors.npy", vectors[order])
    count, dims = vectors.shape
    del vectors
    rank(name, questions, out)
    info = {"model": compare.RUNS[name][:2], "part": [part, parts], "count": count, "dims": dims}
    for file in ("keys.npy", "vectors.npy", "questions.npy", "top.npz"):
        info[file] = hashlib.sha256(open(f"{out}/{file}", "rb").read()).hexdigest()
    json.dump(info, open(f"{out}/info.json", "w"))
    print("DONE", info, f"{(time.time() - start) / 60:.0f} min", flush=True)


if __name__ == "__main__":
    if sys.argv[1] == "embed":
        embed(sys.argv[2], int(sys.argv[3]))
    else:
        SIZE = compare.RUNS[sys.argv[3]][5]
        main()
