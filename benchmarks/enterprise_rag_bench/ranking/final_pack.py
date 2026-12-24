"""Make the Kaggle notebook of the final check: ids and positions, no texts.

usage: ERB_ZIP=all_documents.zip final_pack.py work.json out.packed out.ipynb
"""
import base64
import json
import sys
from pathlib import Path

import final_kaggle

work = json.load(open(sys.argv[1]))
keys = final_kaggle.archive_keys()
data = final_kaggle.pack(work, keys)
again = final_kaggle.unpack(data, keys)
for name, part in work.items():
    assert again[name]["questions"] == part["questions"]
    assert again[name]["pairs"] == {q: [p[:5] if name == "erb" else p for p in pairs]
                                    for q, pairs in part["pairs"].items()}
assert again["erb"]["documents"] == work["erb"]["documents"]
Path(sys.argv[2]).write_bytes(data)
packed = base64.b64encode(data).decode()
here = Path(__file__).parent
files = {name: (here / name).read_text() for name in ("kaggle_rerank.py", "final_kaggle.py")}


def cell(source):
    return {"cell_type": "code", "execution_count": None, "metadata": {"trusted": True},
            "outputs": [], "source": source}


cells = [
    cell("import base64, os\nos.makedirs('/tmp/rr', exist_ok=True)\n"
         f"open('/tmp/rr/work.packed', 'wb').write(base64.b64decode('{packed}'))\n"
         f"for name, text in {files!r}.items():\n    open('/tmp/rr/' + name, 'w').write(text)"),
    cell("!pip install -q sentence-transformers==6.3.0 transformers==5.22.2 2>&1 | tail -3\n"
         "!nvidia-smi -L\n"
         "!python /tmp/rr/final_kaggle.py /tmp/rr/work.packed /kaggle/working"),
]
json.dump({"cells": cells, "metadata": {"kernelspec": {
    "display_name": "Python 3", "language": "python", "name": "python3"},
    "language_info": {"name": "python"}}, "nbformat": 4, "nbformat_minor": 4},
    open(sys.argv[3], "w"))
print(len(packed), "characters")
