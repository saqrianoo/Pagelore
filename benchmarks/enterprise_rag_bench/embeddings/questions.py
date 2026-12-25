"""The questions file of the full run. The extra questions reuse the ids of main
ones, so theirs are prefixed ``x_``, as in ../ranking. Holds no answers.

usage: questions.py main.pkl extra.pkl out.json
"""
import json
import pickle
import sys

main, extra = (pickle.load(open(p, "rb"))["questions"] for p in sys.argv[1:3])
questions = {q: v["question"] for q, v in main.items()}
questions.update({"x_" + q: v["question"] for q, v in extra.items()})
assert len(questions) == len(main) + len(extra)
json.dump(questions, open(sys.argv[3], "w"))
print(len(questions), "questions")
