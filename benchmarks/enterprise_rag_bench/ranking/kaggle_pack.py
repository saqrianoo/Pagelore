"""Make a Kaggle notebook that reranks a pool with several models.

The notebook holds only the questions and, for each pair, the document's id and
the position of its best chunk. The texts are read from the public archive there.

usage: kaggle_pack.py pool.pkl out.ipynb
"""
import base64
import json
import lzma
import pickle
import sys
from pathlib import Path

pool = pickle.load(open(sys.argv[1], "rb"))
ids = sorted({doc for docs in pool["pool"].values() for doc, _ in docs})
number = {doc: i for i, doc in enumerate(ids)}
pairs = {}
for question, docs in pool["pool"].items():
    rows = []
    for doc, chunk_id in docs:
        chunk = pool["chunks"][chunk_id]
        start = pool["documents"][chunk["document"]].index(chunk["text"])
        rows.append([number[doc], start, len(chunk["text"])])
    pairs[question] = rows
work = {"documents": ids, "questions": pool["questions"], "pairs": pairs}
packed = base64.b64encode(lzma.compress(json.dumps(work).encode())).decode()
script = (Path(__file__).parent / "kaggle_rerank.py").read_text()


def cell(source):
    return {"cell_type": "code", "execution_count": None, "metadata": {"trusted": True},
            "outputs": [], "source": source}


cells = [
    cell("import base64, lzma, os\nos.makedirs('/tmp/rr', exist_ok=True)\n"
         f"open('/tmp/rr/work.json', 'wb').write(lzma.decompress(base64.b64decode('{packed}')))\n"
         f"open('/tmp/rr/rerank.py', 'w').write({script!r})"),
    cell("!pip install -q sentence-transformers==6.3.0 transformers==5.22.2 2>&1 | tail -3\n"
         "!nvidia-smi -L\n"
         "!python /tmp/rr/rerank.py /tmp/rr/work.json /kaggle/working"),
]
json.dump({"cells": cells, "metadata": {"kernelspec": {
    "display_name": "Python 3", "language": "python", "name": "python3"},
    "language_info": {"name": "python"}}, "nbformat": 4, "nbformat_minor": 4},
    open(sys.argv[2], "w"))
print(len(ids), "documents,", sum(map(len, pairs.values())), "pairs,", len(packed), "characters")
