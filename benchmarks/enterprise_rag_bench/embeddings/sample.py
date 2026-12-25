"""The work file of the comparison: development questions, and the documents that
keyword search and bge-small rank highest for them (hard negatives). The random
documents are drawn in the notebook. Holds ids and questions, no document texts.

usage: sample.py main.pkl out.json
"""
import json
import pickle
import sys
from pathlib import Path

DEPTH = 10
split = json.load(open(Path(__file__).parent.parent / "ranking" / "split.json"))
data = pickle.load(open(sys.argv[1], "rb"))
questions, pool = {}, set()
for q in split["dev"]:
    question = data["questions"][q]
    questions[q] = {"question": question["question"], "type": question["question_type"],
                    "gold": question["expected_doc_ids"]}
    pool.update(question["expected_doc_ids"])
    for kind in ("keyword", "vector"):
        pool.update(data["chunks"][c][2] for c, _ in data["found"][q][kind][:DEPTH])
json.dump({"questions": questions, "pool": sorted(pool)}, open(sys.argv[2], "w"))
print(len(questions), "questions,", len(pool), "documents in the pool")
