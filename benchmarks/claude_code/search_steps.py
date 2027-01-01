"""Does an agent that searches in several steps find more than one search?

Claude Code (``claude -p``) gets a question from EnterpriseRAG-Bench and
Pagelore's MCP tools that read, and returns the documents that hold the
answer. That list is compared with the first 10 documents of one plain search
for the question's own words. See ``current_documents.py`` for how Claude Code
runs here, and what it is for.

The questions are 10 development questions (``split.json``) whose answer needs
several documents, drawn with a fixed seed; ``--set 2`` is 10 others, to test a
change that the first ones suggested. They are harder than the average question,
so their recall is not comparable with the benchmark's totals.

    python search_steps.py search             # one plain search per question
    python search_steps.py run --limit 2      # asks Claude
    python search_steps.py run
    python search_steps.py report

Pagelore must hold the benchmark's documents, each with its id in the
benchmark as ``external_id``.
"""
import argparse
import json
import random
import sys
from pathlib import Path

import httpx
from current_documents import ask, check_plan

HERE = Path(__file__).parent
SPLIT = HERE.parent / "enterprise_rag_bench" / "ranking" / "split.json"
QUESTIONS = Path.home() / ".pagelore-bench" / "erb" / "code" / "questions.jsonl"
FOLDER = Path.home() / ".pagelore-claude-code" / "search"
SEED, FIRST = 20270101, 10
# Question types, and how many to draw: "all/every" questions first.
DRAW = ((("completeness",), 4), (("project_related",), 3), (("constrained", "conflicting_info"), 3))

SYSTEM = """You answer questions about the company Redwood Inference from its documents \
(wiki, tickets, email, Slack, code, calls), which you reach with the Pagelore tools. \
Use only project {project}. {mode_note}

Find every document that holds a part of the answer, not only the first good one: an answer is \
often spread over several documents, sometimes of different kinds. Return their document_id \
values, the most useful first, at most 10, and leave out documents that do not help."""
MODE_NOTE = {"keyword": 'Only keyword search works on this server: always pass mode="keyword".',
             "hybrid": "", "vector": 'Always pass mode="vector".'}
SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["answer", "document_ids"],
    "properties": {
        "answer": {"type": "string", "description": "The answer, in at most 150 words."},
        "document_ids": {"type": "array", "items": {"type": "integer"}, "maxItems": FIRST,
                         "description": "The documents that hold the answer, best first."}}}


def drawn(path: Path, number: int = 1) -> list:
    """A set of questions, the same ones each time; sets share no question."""
    development = set(json.loads(SPLIT.read_text())["dev"])
    questions = {q["question_id"]: q for q in map(json.loads, path.open())
                 if q["question_id"] in development and len(q["expected_doc_ids"]) > 1}
    rng, used = random.Random(SEED), set()
    for _ in range(number):
        picked = []
        for types, count in DRAW:
            ids = sorted(i for i, q in questions.items()
                         if q["question_type"] in types and i not in used)
            picked += sorted(rng.sample(ids, count))
        used.update(picked)
    return [questions[i] for i in picked]


def document_ids(shown) -> set:
    """Every document named in what the tools returned."""
    found = set()
    if isinstance(shown, str):
        try:
            return document_ids(json.loads(shown))
        except ValueError:
            return found
    if isinstance(shown, dict):
        if isinstance(shown.get("document_id"), int):
            found.add(shown["document_id"])
        shown = list(shown.values())
    if isinstance(shown, list):
        for item in shown:
            if isinstance(item, (dict, list)) or (isinstance(item, str) and item[:1] in "{["):
                found |= document_ids(item)
    return found


class Names:
    """The benchmark's id of a document in Pagelore."""

    def __init__(self, url: str, project: int):
        self.client, self.project, self.known = httpx.Client(base_url=url, timeout=60), project, {}

    def __getitem__(self, document_id: int) -> str:
        if document_id not in self.known:
            answer = self.client.get(f"/api/v1/projects/{self.project}/documents/{document_id}")
            # An id the agent made up finds nothing.
            self.known[document_id] = (answer.json().get("external_id") if answer.is_success
                                       else None) or f"unknown {document_id}"
        return self.known[document_id]


def read(path: Path) -> list:
    return [json.loads(line) for line in path.open()] if path.exists() else []


def append(path: Path, row: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as out:
        out.write(json.dumps(row, ensure_ascii=False) + "\n")


def recall(found, question: dict, first: int = FIRST) -> float:
    gold = set(question["expected_doc_ids"])
    return 100 * len(gold & set(list(found)[:first])) / len(gold)


def search(args) -> None:
    path = args.folder / f"one_search.{args.mode}.{args.set}.jsonl"
    path.unlink(missing_ok=True)
    names = Names(args.url, args.project)
    for question in drawn(args.questions, args.set):
        body = {"query": question["question"], "project_ids": [args.project], "mode": args.mode,
                "top_k": 50, "max_per_document": 1}
        answer = names.client.post("/api/v1/retrieve", json=body)
        answer.raise_for_status()
        found = [names[r["document_id"]] for r in answer.json()["results"]]
        append(path, {"question_id": question["question_id"], "documents": found})
        print(f"{question['question_id']}  first 10: {recall(found, question):5.1f}   "
              f"first 50: {recall(found, question, 50):5.1f}")


def run(args) -> None:
    check_plan()
    path = args.folder / f"agent.{args.arm}.{args.set}.jsonl"
    done = {row["question_id"] for row in read(path)}
    names = Names(args.url, args.project)
    system = SYSTEM.format(project=args.project, mode_note=MODE_NOTE[args.mode]).strip()
    waiting = [q for q in drawn(args.questions, args.set) if q["question_id"] not in done]
    for question in waiting[:args.limit]:
        got = ask(question["question"], args.url, args.model, system, SCHEMA, timeout=900,
                  max_turns=args.max_turns, fields=("answer", "document_ids"))
        if got["error"] and "max_turns" not in got["error"]:
            # Most likely the plan's limit: stop, and go on later from here.
            sys.exit(f"{question['question_id']}: stopped: {got['error']}")
        got["documents"] = [names[i] for i in dict.fromkeys(got["document_ids"] or [])]
        got["seen"] = sorted({names[i] for i in document_ids(got["shown"])})
        got["question_id"] = question["question_id"]
        append(path, got)
        print(f"{question['question_id']}  found {recall(got['documents'], question):5.1f}   "
              f"seen {recall(got['seen'], question, None):5.1f}   "
              f"{len(got['documents'])} documents, {len(got['calls'])} calls, "
              f"{got['input_tokens']} tokens in, {got['seconds']} s"
              f"{'  ' + got['error'] if got['error'] else ''}", flush=True)
        limits = got["limits"][-1] if got["limits"] else None
        if limits:
            print(f"    plan: {json.dumps(limits)}", flush=True)


def report(args) -> None:
    questions = {q["question_id"]: q for q in drawn(args.questions, args.set)}
    searched = {r["question_id"]: r["documents"]
                for r in read(args.folder / f"one_search.{args.mode}.{args.set}.jsonl")}
    rows = [r for r in read(args.folder / f"agent.{args.arm}.{args.set}.jsonl")
            if r["question_id"] in searched]
    if not rows:
        sys.exit("Nothing to compare yet: run `search` and `run` first.")
    print(f"{'question':10} {'type':17} gold  search@10  search@50  agent  agent saw  "
          "listed  calls")
    table = []
    for row in rows:
        question = questions[row["question_id"]]
        one = searched[row["question_id"]]
        line = (recall(one, question), recall(one, question, 50),
                recall(row["documents"], question), recall(row["seen"], question, None),
                len(row["documents"]), len(row["calls"]))
        table.append(line)
        print(f"{row['question_id']:10} {question['question_type']:17} "
              f"{len(question['expected_doc_ids']):4}  {line[0]:9.1f}  {line[1]:9.1f}  "
              f"{line[2]:5.1f}  {line[3]:9.1f}  {line[4]:6}  {line[5]:5}")
    mean = [sum(column) / len(table) for column in zip(*table)]
    print(f"{'mean':10} {'':17} {'':4}  {mean[0]:9.1f}  {mean[1]:9.1f}  {mean[2]:5.1f}"
          f"  {mean[3]:9.1f}  {mean[4]:6.1f}  {mean[5]:5.1f}")
    better = sum(line[2] > line[0] for line in table)
    worse = sum(line[2] < line[0] for line in table)
    print(f"agent against one search: {better} better, {worse} worse, "
          f"{len(table) - better - worse} the same")
    for key in ("input_tokens", "output_tokens", "seconds"):
        print(f"{key} per question: {sum(r[key] or 0 for r in rows) / len(rows):.0f}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("command", choices=("search", "run", "report"))
    parser.add_argument("--url", default="http://127.0.0.1:8012")
    parser.add_argument("--project", type=int, default=2)
    parser.add_argument("--set", type=int, choices=(1, 2), default=1, help="which 10 questions")
    parser.add_argument("--mode", choices=tuple(MODE_NOTE), default="keyword",
                        help="the search mode to compare (default: %(default)s)")
    parser.add_argument("--arm", default="haiku", help="a name for the agent's results")
    parser.add_argument("--model", default="haiku")
    parser.add_argument("--max-turns", type=int, default=30)
    parser.add_argument("--limit", type=int, default=None, help="ask at most this many")
    parser.add_argument("--questions", type=Path, default=QUESTIONS)
    parser.add_argument("--folder", type=Path, default=FOLDER)
    args = parser.parse_args()
    {"search": search, "run": run, "report": report}[args.command](args)


if __name__ == "__main__":
    main()
