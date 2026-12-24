"""Check: do the cached candidates give the published run's top 10?

usage: reproduce.py main.pkl folder-with-saved-results
"""
import json
import sys

import rank

data = rank.load(sys.argv[1])
for name in ("keyword", "vector", "hybrid"):
    saved = {r["question_id"]: r["document_ids"]
             for r in map(json.loads, open(f"{sys.argv[2]}/erb.{name}.k10.jsonl"))}
    same = same_set = 0
    for question, found in data["found"].items():
        keyword = [c for c, _ in found["keyword"][:100]]
        vector = [c for c, _ in found["vector100"]]
        ids = {"keyword": keyword, "vector": vector, "hybrid": rank.fuse(vector, keyword)}[name]
        docs = rank.documents(ids, data["chunks"])[:10]
        same += docs == saved[question]
        same_set += set(docs) == set(saved[question])
    print(f"{name}: same documents {same_set}, same order {same}, of {len(saved)}")
