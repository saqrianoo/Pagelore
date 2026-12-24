"""Fixed split of the benchmark questions: 40% to develop on, 60% held out.

usage: split.py questions.jsonl extra_questions.jsonl out.json

Only questions with gold documents are used, split within each question type.
The benchmark's extra metadata questions join the development part, except
those that share a gold document with a main question.
"""
import collections
import json
import random
import sys

SEED, DEV_SHARE = 20261223, 0.4

main, extra, out = sys.argv[1:4]
main = [q for q in map(json.loads, open(main)) if q["expected_doc_ids"]]
extra = [q for q in map(json.loads, open(extra)) if q["expected_doc_ids"]]
by_type = collections.defaultdict(list)
for question in main:
    by_type[question["question_type"]].append(question["question_id"])
rng = random.Random(SEED)
dev, test = [], []
for kind in sorted(by_type):
    ids = sorted(by_type[kind])
    rng.shuffle(ids)
    cut = round(len(ids) * DEV_SHARE)
    dev += ids[:cut]
    test += ids[cut:]
gold = {doc for q in main for doc in q["expected_doc_ids"]}
kept = [q["question_id"] for q in extra if not gold & set(q["expected_doc_ids"])]
# Main questions of the two parts can share gold documents: report how many.
docs = {q["question_id"]: set(q["expected_doc_ids"]) for q in main}
shared = set().union(*(docs[i] for i in dev)) & set().union(*(docs[i] for i in test))
json.dump({"seed": SEED, "dev": sorted(dev), "test": sorted(test), "dev_extra": sorted(kept)},
          open(out, "w"), indent=0)
print(f"dev {len(dev)}, held out {len(test)}, extra dev {len(kept)}; "
      f"gold documents in both parts: {len(shared)}")
