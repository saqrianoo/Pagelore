"""Make the notebook of rerank_kaggle.py: ids and positions, no document texts.

usage: ERB_ZIP=all_documents.zip rerank_pack.py parts out.json out.ipynb final.json cache.pkl...

parts is "dev,extra", and "test" once the setup is chosen (Kaggle takes notebooks up
to about 1 MB, so they don't fit in one). HotpotQA goes with the first.
final.json is ../ranking/final_work.py's output, for HotpotQA's questions and
keyword results. The caches are the ones merge_top.py wrote.
"""
import base64
import json
import sys
from pathlib import Path

HERE = Path(__file__).parent
RANKING = HERE.parent / "ranking"
sys.path.insert(0, str(RANKING))
import final_kaggle  # noqa: E402
import final_work  # noqa: E402

final_work.SETUPS = ((0.5, 200),)  # every candidate of both searches
parts = sys.argv.pop(1).split(",")
erb = final_work.enterprise(sys.argv[4:], parts)
work = {"erb": erb}
if "dev" in parts:
    hotpot = json.load(open(sys.argv[3]))["hotpot"]
    work["hotpot"] = {"size": hotpot["size"], "questions": hotpot["questions"], "gold": hotpot["gold"],
                      "pairs": {q: lists["keyword"] for q, lists in hotpot["lists"].items()}}
json.dump(work, open(sys.argv[1], "w"))
keys = final_kaggle.archive_keys()
data = final_kaggle.pack(work, keys)
again = final_kaggle.unpack(data, keys)
assert again["erb"]["pairs"] == {q: [p[:5] for p in ps] for q, ps in work["erb"]["pairs"].items()}
assert again["erb"]["documents"] == work["erb"]["documents"]
assert again.get("hotpot", {}).get("pairs") == work.get("hotpot", {}).get("pairs")
files = {path.name: path.read_text() for path in (
    HERE / "rerank_kaggle.py", HERE / "kaggle_compare.py", RANKING / "rank.py",
    RANKING / "final_kaggle.py", RANKING / "kaggle_rerank.py")}
packed = base64.b64encode(data).decode()


def cell(source):
    return {"cell_type": "code", "execution_count": None, "metadata": {"trusted": True},
            "outputs": [], "source": source}


cells = [
    cell("import base64, os\nos.makedirs('/tmp/rr', exist_ok=True)\n"
         f"open('/tmp/rr/work.packed', 'wb').write(base64.b64decode('{packed}'))\n"
         f"for name, text in {files!r}.items():\n    open('/tmp/rr/' + name, 'w').write(text)"),
    cell("!pip install -q sentence-transformers==6.3.0 transformers==5.22.2 2>&1 | tail -3\n"
         "!nvidia-smi -L\n"
         "!python /tmp/rr/rerank_kaggle.py /tmp/rr/work.packed /kaggle/working"),
]
json.dump({"cells": cells, "metadata": {"kernelspec": {
    "display_name": "Python 3", "language": "python", "name": "python3"},
    "language_info": {"name": "python"}}, "nbformat": 4, "nbformat_minor": 4}, open(sys.argv[2], "w"))
print({name: sum(map(len, part["pairs"].values())) for name, part in work.items()},
      len(packed), "characters")
