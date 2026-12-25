"""Make a Kaggle notebook: the comparison, or with "full" the whole benchmark
embedded with one model.

usage: kaggle_pack.py work.json pkg_dir out.ipynb [speed | model,model]
       kaggle_pack.py questions.json pkg_dir out.ipynb full model [part/parts] [document limit]
"""
import base64
import io
import json
import sys
import tarfile
from pathlib import Path

HERE = Path(__file__).parent
work, package, out, *mode = sys.argv[1:]
script = "kaggle_compare.py"
if mode[:1] == ["full"]:
    script, mode = "kaggle_embed.py", mode[1:]


def clean(item):
    item.uid = item.gid = item.mtime = 0
    item.uname = item.gname = ""
    return None if "__pycache__" in item.name else item


packed = io.BytesIO()
with tarfile.open(fileobj=packed, mode="w:xz") as tar:
    for path, name in ((work, "work.json"), (package, "pkg"),
                       (HERE / "kaggle_compare.py", "kaggle_compare.py"),
                       (HERE / "kaggle_embed.py", "kaggle_embed.py"),
                       (HERE / "chunk_texts.py", "chunk_texts.py")):
        tar.add(path, name, filter=clean)
text = base64.b64encode(packed.getvalue()).decode()


def cell(source):
    return {"cell_type": "code", "execution_count": None, "metadata": {"trusted": True},
            "outputs": [], "source": source}


cells = [
    cell("import base64, io, tarfile\n"
         f"tarfile.open(fileobj=io.BytesIO(base64.b64decode('{text}'))).extractall('/tmp/emb', filter='data')"),
    cell("!pip install -q sentence-transformers==6.3.0 transformers==5.22.2 2>&1 | tail -3\n"
         "!nvidia-smi -L\n"
         f"!python /tmp/emb/{script} /tmp/emb/work.json /kaggle/working {' '.join(mode)}"),
]
json.dump({"cells": cells, "metadata": {"kernelspec": {
    "display_name": "Python 3", "language": "python", "name": "python3"},
    "language_info": {"name": "python"}}, "nbformat": 4, "nbformat_minor": 4}, open(out, "w"))
print(len(text), "characters")
