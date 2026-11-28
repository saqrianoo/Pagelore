#!/usr/bin/env python3
"""Compare Pagelore's native extractor with Docling on your own documents.

Against a running Pagelore server (Docling installed: uv sync --extra docling),
it:

1. creates two throwaway projects with the same chunking, one per extractor;
2. uploads the same files to both, timing each file;
3. gets test questions: your own (--questions) or written by the server's LLM
   (--generate N: half from each project's chunks, so neither extractor has
   the home advantage);
4. pins each question's answer to a quote (for generated questions, the
   passage words the LLM gave as the answer), so one question set is valid
   for both projects: a result counts when its chunk contains the quote
   (words only: case, punctuation and Markdown are ignored);
5. runs POST /projects/{id}/evaluate on both and prints the metrics side by
   side, with the questions only one extractor answered;
6. deletes the projects (--keep to look at them afterwards).

    uv run python scripts/compare_extractors.py ~/docs --generate 40 --save-questions q.json
    uv run python scripts/compare_extractors.py ~/docs --questions q.json \\
        --chunking '{"chunk_size": 800}' --configs configs.json --output report.json

Questions file (also what --save-questions writes, to rerun with the same set):

    {"questions": [{"id": "q1", "query": "How much did revenue grow in Q3?",
                    "relevant": [{"file": "report.pdf", "text": "revenue grew 12 percent"}]}]}

A relevant item names a file, and optionally a quote the answer contains
(without one, any result from the file counts).
"""
import argparse
import json
import math
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import httpx

EXTRACTORS = ("native", "docling")
MAX_QUESTIONS = 500  # POST .../evaluate accepts at most this many
METRICS = ("hit_rate", "mrr", "ndcg", "recall", "precision", "latency_ms_avg")
ARCHIVE_SUFFIXES = (".zip", ".tar", ".tgz", ".tar.gz", ".tbz2", ".tar.bz2", ".txz", ".tar.xz")

# As EvaluationController.normalize_text: the words, lowercased.
_WORD = re.compile(r"[^\W_]+")


def normalize(text: Optional[str]) -> str:
    return " ".join(_WORD.findall((text or "").lower()))


def contains(text: str, quote: str) -> bool:
    return bool(quote) and f" {quote} " in f" {text} "


class CompareError(RuntimeError):
    """A problem worth a one-line message (exit code 1)."""


def log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


# ------------------------- the API -------------------------

class Pagelore:
    def __init__(self, client: httpx.Client):
        self.client = client

    def call(self, method: str, path: str, expect: Sequence[int] = (200,), **kwargs) -> Any:
        try:
            response = self.client.request(method, "/api/v1" + path, **kwargs)
        except httpx.TimeoutException:
            raise CompareError(f"{method} {path}: no reply within --timeout "
                               f"{self.client.timeout.read:g}s; a slow LLM or a big file "
                               "needs more")
        except httpx.HTTPError as error:
            raise CompareError(f"{method} {path} failed: {type(error).__name__}: {error}")
        if response.status_code not in expect:
            try:
                detail = response.json().get("detail", response.text)
            except ValueError:
                detail = response.text
            raise CompareError(f"{method} {path}: HTTP {response.status_code}: "
                               f"{str(detail)[:500]}")
        return response.json() if response.content else None

    def file_types(self) -> dict:
        return self.call("GET", "/data/file-types")

    def create_project(self, name: str, chunking: dict) -> dict:
        return self.call("POST", "/projects", expect=(201,),
                         json={"project_name": name, "chunking": chunking})

    def delete_project(self, project_id: int) -> None:
        self.call("DELETE", f"/projects/{project_id}", expect=(204, 404))

    def upload(self, project_id: int, path: Path) -> dict:
        with path.open("rb") as handle:
            response = self.call("POST", f"/projects/{project_id}/documents",
                                 files=[("files", (path.name, handle))],
                                 data={"process": "true", "background": "false"})
        return response["results"][0]

    def document(self, project_id: int, document_id: int) -> dict:
        return self.call("GET", f"/projects/{project_id}/documents/{document_id}",
                         params={"with_sections": "true"})

    def generate_questions(self, project_id: int, count: int, seed: Optional[int],
                           instructions: Optional[str], min_chars: Optional[int] = None) -> dict:
        body = {"count": count, "seed": seed}
        if min_chars is not None:
            body["min_chars"] = min_chars
        if instructions:
            body["instructions"] = instructions
        try:
            return self.call("POST", f"/projects/{project_id}/evaluation/questions", json=body)
        except CompareError as error:
            if "HTTP 409" in str(error):
                raise CompareError("The server has no LLM to write questions (set LLM_PROVIDER, "
                                   "e.g. OLLAMA) - or bring your own with --questions.")
            raise

    def evaluate(self, project_id: int, body: dict) -> dict:
        return self.call("POST", f"/projects/{project_id}/evaluate", json=body)


# ------------------------- inputs -------------------------

def collect_files(paths: Sequence[str]) -> List[Path]:
    files = []
    for name in paths:
        path = Path(name).expanduser()
        if path.is_dir():
            files += sorted(p for p in path.rglob("*")
                            if p.is_file() and not any(part.startswith(".")
                                                       for part in p.relative_to(path).parts))
        elif path.is_file():
            files.append(path)
        else:
            raise CompareError(f"No such file or folder: {name}")
    if not files:
        raise CompareError("No files to compare.")
    archives = [p.name for p in files if p.name.lower().endswith(ARCHIVE_SUFFIXES)]
    if archives:
        raise CompareError(f"Unpack archives first (questions refer to files by name): "
                           f"{', '.join(archives[:5])}")
    names = {}
    for path in files:
        if path.name in names:
            raise CompareError(f"Two files are named {path.name!r} ({names[path.name]} and "
                               f"{path}): questions refer to files by name, so rename one.")
        names[path.name] = path
    return files


def load_json_option(value: Optional[str], what: str) -> Any:
    """A JSON value given inline or as a path to a JSON file."""
    if value is None:
        return None
    path = Path(value).expanduser()
    try:
        return json.loads(path.read_text() if path.is_file() else value)
    except ValueError as error:
        raise CompareError(f"{what} is not valid JSON: {error}")


def load_questions(value: str, file_names: Iterable[str]) -> List[dict]:
    data = load_json_option(value, "--questions")
    questions = data.get("questions") if isinstance(data, dict) else data
    if not isinstance(questions, list) or not questions:
        raise CompareError("--questions needs a list of questions (or {\"questions\": [...]}).")
    known = set(file_names)
    checked = []
    for number, question in enumerate(questions, start=1):
        where = f"question {number}"
        if not isinstance(question, dict) or not str(question.get("query") or "").strip():
            raise CompareError(f"{where} needs a query.")
        relevant = question.get("relevant")
        if not isinstance(relevant, list) or not relevant:
            raise CompareError(f"{where} needs a relevant list of {{\"file\", \"text\"}} items.")
        items = []
        for item in relevant:
            if not isinstance(item, dict) or item.get("file") not in known:
                got = item.get("file") if isinstance(item, dict) else item
                raise CompareError(f"{where}: relevant items need a file among the files given "
                                   f"(got {got!r}).")
            items.append({"file": item["file"], **({"text": item["text"]} if item.get("text")
                                                   else {})})
        checked.append({"id": str(question.get("id") or f"q{number}"),
                        "query": question["query"], "relevant": items,
                        **{k: question[k] for k in ("origin", "quote_in_other") if k in question}})
    ids = [q["id"] for q in checked]
    if len(set(ids)) < len(ids):
        raise CompareError(f"Question ids must be unique: "
                           f"{sorted({i for i in ids if ids.count(i) > 1})[:5]}")
    if len(checked) > MAX_QUESTIONS:
        raise CompareError(f"At most {MAX_QUESTIONS} questions (got {len(checked)}).")
    return checked


# ------------------------- the comparison -------------------------

class Comparison:
    def __init__(self, api: Pagelore, files: Sequence[Path], chunking: Optional[dict] = None,
                 configs: Optional[list] = None, top_k: int = 5, keep: bool = False,
                 prefix: str = "compare"):
        self.api = api
        self.files = list(files)
        self.chunking = dict(chunking or {})
        self.chunking.pop("extractor", None)
        self.configs = configs
        self.top_k = top_k
        self.keep = keep
        self.prefix = prefix
        self.projects: Dict[str, int] = {}
        self.documents: Dict[str, Dict[str, dict]] = {e: {} for e in EXTRACTORS}
        self.texts: Dict[str, Dict[str, str]] = {e: {} for e in EXTRACTORS}
        self.file_rows: List[dict] = []
        self.warnings: List[str] = []

    # ----- setup -----

    def check_server(self) -> None:
        types = {t["loader"]: t for t in self.api.file_types()["file_types"]}
        docling = types.get("DOCLING")
        if docling is None:
            raise CompareError("This Pagelore server has no Docling extractor (update it).")
        if not docling["available"]:
            raise CompareError("Docling is not installed on the server: "
                               f"{'; '.join(docling['missing'])}.")

    def create_projects(self) -> None:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        for extractor in EXTRACTORS:
            project = self.api.create_project(f"{self.prefix}-{extractor}-{stamp}",
                                              {**self.chunking, "extractor": extractor})
            self.projects[extractor] = project["project_id"]
            log(f"Project {project['project_id']}: {project['project_name']}")

    def delete_projects(self) -> None:
        for extractor, project_id in self.projects.items():
            try:
                self.api.delete_project(project_id)
            except CompareError as error:
                self.warnings.append(f"Could not delete the {extractor} project {project_id}: "
                                     f"{error}")

    def upload(self) -> None:
        for number, path in enumerate(self.files, start=1):
            row = {"file": path.name}
            for extractor in EXTRACTORS:
                log(f"[{number}/{len(self.files)}] {extractor:7} {path.name} ...")
                started = time.perf_counter()
                result = self.api.upload(self.projects[extractor], path)
                seconds = time.perf_counter() - started
                document = result.get("document") or {}
                metadata = document.get("document_metadata") or {}
                row[extractor] = {
                    "status": result["status"], "seconds": round(seconds, 2),
                    "loader": document.get("loader"), "chunks": document.get("chunk_count"),
                    "pages": metadata.get("page_count"),
                    "message": result.get("message") or document.get("error"),
                    "docling_error": metadata.get("docling_error"),
                }
                if result["status"] == "indexed" and document:
                    self.documents[extractor][path.name] = document
                    full = self.api.document(self.projects[extractor], document["document_id"])
                    self.texts[extractor][path.name] = normalize(
                        "\n".join(s.get("text") or "" for s in full.get("sections") or ()))
                    row[extractor]["words"] = len(self.texts[extractor][path.name].split())
            self.file_rows.append(row)

    # ----- questions -----

    def generate(self, count: int, seed: Optional[int], instructions: Optional[str],
                 min_chars: Optional[int] = None) -> List[dict]:
        questions = []
        shares = {EXTRACTORS[0]: math.ceil(count / 2), EXTRACTORS[1]: count // 2}
        for extractor, share in shares.items():
            if share == 0:
                continue
            other = EXTRACTORS[1] if extractor == EXTRACTORS[0] else EXTRACTORS[0]
            log(f"Writing {share} questions from the {extractor} chunks (LLM) ...")
            response = self.api.generate_questions(self.projects[extractor], share, seed,
                                                   instructions, min_chars)
            self.warnings += [f"{extractor} questions: {w}" for w in response.get("warnings", [])]
            unanswered = 0
            for question in response["questions"]:
                source = question.get("source") or {}
                file_name, answer = source.get("file_name"), source.get("answer")
                if not answer:  # the LLM gave no words of the passage as the answer
                    unanswered += 1
                    continue
                questions.append({"id": f"{extractor}-{question['id']}",
                                  "query": question["query"],
                                  "relevant": [{"file": file_name, "text": answer}],
                                  "origin": extractor,
                                  "quote_in_other": contains(self.texts[other].get(file_name, ""),
                                                             normalize(answer))})
            if unanswered:
                self.warnings.append(f"{unanswered} question(s) written from {extractor} chunks "
                                     "were left out: the LLM did not quote the answer from the "
                                     "passage (or the server is older than source.answer).")
        if not questions:
            raise CompareError("The LLM wrote no usable questions.")
        return questions

    def translate(self, questions: Sequence[dict], extractor: str
                  ) -> Tuple[List[dict], List[str]]:
        """The questions for one project: files become its document ids.
        Questions about a file the project did not index are left out."""
        translated, skipped = [], []
        for question in questions:
            items = []
            for item in question["relevant"]:
                document = self.documents[extractor].get(item["file"])
                if document is not None:
                    items.append({"document_id": document["document_id"],
                                  **({"text": item["text"]} if item.get("text") else {})})
            if items:
                translated.append({"id": question["id"], "query": question["query"],
                                   "relevant": items})
            else:
                skipped.append(question["id"])
        return translated, skipped

    # ----- evaluation -----

    def evaluate(self, questions: Sequence[dict]) -> dict:
        per_extractor = {e: self.translate(questions, e) for e in EXTRACTORS}
        skipped = set().union(*(set(s) for _, s in per_extractor.values()))
        if skipped:
            self.warnings.append(f"{len(skipped)} question(s) left out: their file was not "
                                 f"indexed by both extractors ({sorted(skipped)[:10]})")
        common = [q for q in questions if q["id"] not in skipped]
        if not common:
            raise CompareError("No question is about a file both extractors indexed.")
        ids = {q["id"] for q in common}
        reports = {}
        for extractor in EXTRACTORS:
            log(f"Evaluating the {extractor} project on {len(common)} questions ...")
            body = {"questions": [q for q in per_extractor[extractor][0] if q["id"] in ids],
                    "top_k": self.top_k, "details": "all"}
            if self.configs:
                body["configs"] = self.configs
            reports[extractor] = self.api.evaluate(self.projects[extractor], body)
            self.warnings += [f"{extractor} evaluation: {w}"
                              for w in reports[extractor].get("warnings", [])]
        return build_report(self, common, reports)

    def run(self, questions: Optional[List[dict]] = None, generate: int = 0,
            seed: Optional[int] = None, instructions: Optional[str] = None,
            min_chars: Optional[int] = None) -> dict:
        self.check_server()
        self.create_projects()
        try:
            self.upload()
            if questions is None:
                questions = self.generate(generate, seed, instructions, min_chars)
            report = self.evaluate(questions)
            report["questions"] = questions
            return report
        finally:
            if self.keep:
                log(f"Kept the projects: {self.projects}")
            else:
                self.delete_projects()


# ------------------------- the report -------------------------

def build_report(comparison: Comparison, questions: Sequence[dict],
                 reports: Dict[str, dict]) -> dict:
    by_id = {q["id"]: q for q in questions}
    origins = sorted({q.get("origin") for q in questions if q.get("origin")})
    configs = []
    native, docling = (reports[e] for e in EXTRACTORS)
    for left in native["configs"]:
        right = next(c for c in docling["configs"] if c["name"] == left["name"])
        hits = {e: {d["id"]: d for d in c.get("details") or ()}
                for e, c in zip(EXTRACTORS, (left, right))}
        only = {e: [] for e in EXTRACTORS}
        for question_id in by_id:
            found = {e: bool(hits[e].get(question_id, {}).get("hit")) for e in EXTRACTORS}
            for extractor in EXTRACTORS:
                other = [e for e in EXTRACTORS if e != extractor][0]
                if found[extractor] and not found[other]:
                    question = by_id[question_id]
                    gold = question["relevant"][0]
                    only[extractor].append({"id": question_id, "query": question["query"],
                                            "file": gold["file"], "answer": gold.get("text"),
                                            "quote_in_other": question.get("quote_in_other")})
        by_origin = {}
        for origin in origins:
            asked = [i for i, q in by_id.items() if q.get("origin") == origin]
            by_origin[origin] = {
                e: round(sum(bool(hits[e].get(i, {}).get("hit")) for i in asked) / len(asked), 4)
                for e in EXTRACTORS} if asked else {}
            by_origin[origin]["questions"] = len(asked)
        configs.append({
            "name": left["name"], "options": left["options"],
            "metrics": {e: c["metrics"] for e, c in zip(EXTRACTORS, (left, right))},
            "only_found_by": only, "hit_rate_by_question_origin": by_origin,
        })
    return {
        "projects": comparison.projects,
        "top_k": comparison.top_k,
        "chunking": comparison.chunking,
        "question_count": len(questions),
        "quotes_not_in_other_extraction": sum(1 for q in questions
                                              if q.get("quote_in_other") is False),
        "files": comparison.file_rows,
        "configs": configs,
        "warnings": comparison.warnings,
    }


def _table(rows: Sequence[Sequence[str]]) -> str:
    widths = [max(len(str(row[i])) for row in rows) for i in range(len(rows[0]))]
    lines = ["  ".join(str(cell).ljust(width) for cell, width in zip(row, widths)).rstrip()
             for row in rows]
    lines.insert(1, "  ".join("-" * width for width in widths))
    return "\n".join(lines)


def _file_cell(info: dict) -> str:
    if info["status"] != "indexed":
        return f"{info['status']}: {(info.get('message') or '')[:60]}"
    cell = f"{info['loader']}, {info['chunks']} chunks, {info.get('words', 0)} words, " \
           f"{info['seconds']:.1f}s"
    return cell + (" (fell back to native)" if info.get("docling_error") else "")


def format_report(report: dict) -> str:
    out = ["", f"Files ({len(report['files'])})", ""]
    out.append(_table([["file", "native", "docling"]] +
                      [[r["file"], _file_cell(r["native"]), _file_cell(r["docling"])]
                       for r in report["files"]]))
    totals = {e: sum(r[e]["seconds"] for r in report["files"]) for e in EXTRACTORS}
    out.append(f"\nIngestion time: native {totals['native']:.1f}s, "
               f"docling {totals['docling']:.1f}s")
    for row in report["files"]:
        if row["docling"].get("docling_error"):
            out.append(f"  {row['file']}: Docling failed, so the native loader read it: "
                       f"{row['docling']['docling_error'][:200]}")

    out.append(f"\nRetrieval on {report['question_count']} questions, top_k={report['top_k']}")
    for config in report["configs"]:
        metrics = config["metrics"]
        rows = [["", "native", "docling", "difference"]]
        for name in METRICS:
            a, b = metrics["native"][name], metrics["docling"][name]
            fmt = "{:.1f}" if name.startswith("latency") else "{:.3f}"
            rows.append([name, fmt.format(a), fmt.format(b), ("{:+.1f}" if name.startswith(
                "latency") else "{:+.3f}").format(b - a)])
        out += ["", f"[{config['name']}] {json.dumps(config['options'])}", _table(rows)]
        only = config["only_found_by"]
        out.append(f"Answered by one extractor only: native {len(only['native'])}, "
                   f"docling {len(only['docling'])}")
        for extractor in EXTRACTORS:
            for question in only[extractor][:5]:
                out.append(f"  only {extractor}: {question['query'][:90]} ({question['file']})")
                if question.get("answer"):
                    missing = " (not in the other's text)" if question.get(
                        "quote_in_other") is False else ""
                    out.append(f"      answer: \"{question['answer'][:120]}\"{missing}")
        for origin, shares in config["hit_rate_by_question_origin"].items():
            out.append(f"  hit rate on the {shares['questions']} questions written from {origin} "
                       f"chunks: native {shares['native']:.3f}, docling {shares['docling']:.3f}")

    if report["quotes_not_in_other_extraction"]:
        out.append(f"\n{report['quotes_not_in_other_extraction']} answer quote(s) were not found "
                   "word for word in the other extractor's text (it extracted them differently "
                   "or not at all), so only the extractor they came from can match them. Read "
                   "those answers: one that runs unrelated sentences together means its own "
                   "extractor scrambled the text, and its question rewards that extractor.")
    best = []
    for config in report["configs"]:
        a, b = (config["metrics"][e]["ndcg"] for e in EXTRACTORS)
        verdict = "tie" if abs(a - b) < 1e-9 else ("docling" if b > a else "native")
        best.append(f"{config['name']}: {verdict}")
    out.append("\nHigher nDCG: " + ", ".join(best))
    if report["question_count"] < 30:
        out.append(f"(Only {report['question_count']} questions: a difference of one question "
                   f"is {1 / report['question_count']:.3f} in hit rate. Use more for a decision.)")
    for warning in report["warnings"]:
        out.append(f"Warning: {warning}")
    return "\n".join(out)


# ------------------------- command line -------------------------

def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Compare the native and Docling extractors on your documents "
                    "(retrieval hit rate, MRR, nDCG, recall; ingestion time).")
    parser.add_argument("paths", nargs="+", help="Files or folders to upload.")
    parser.add_argument("--url", default="http://localhost:8000", help="The Pagelore server.")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--questions", help="Your questions: a JSON file (see the top of "
                                            "this script).")
    source.add_argument("--generate", type=int, metavar="N",
                        help="Have the server's LLM write N questions, half from each "
                             "extractor's chunks.")
    parser.add_argument("--seed", type=int, default=1, help="Sample the same chunks again.")
    parser.add_argument("--instructions", help="Extra guidance for the question writer.")
    parser.add_argument("--min-chars", type=int, help="Only write questions about chunks this "
                                                      "long (the server's default: 200).")
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--chunking", help="Chunking options for both projects, as JSON (or "
                                           "a JSON file), e.g. '{\"chunk_size\": 800}'.")
    parser.add_argument("--configs", help="Retrieval configs to compare, as JSON (or a JSON "
                                          "file), as in POST /evaluate. Default: vector, "
                                          "keyword and hybrid.")
    parser.add_argument("--keep", action="store_true", help="Keep the two projects.")
    parser.add_argument("--save-questions", help="Write the questions (with their quotes) here, "
                                                 "to rerun with --questions.")
    parser.add_argument("--output", help="Write the full report as JSON here.")
    parser.add_argument("--timeout", type=float, default=1800.0,
                        help="Seconds per request (Docling on a long PDF takes a while).")
    args = parser.parse_args(argv)
    if args.generate is not None and not 1 <= args.generate <= 400:
        parser.error("--generate takes 1 to 400 (the server writes up to 200 per project).")
    if not 1 <= args.top_k <= 100:
        parser.error("--top-k takes 1 to 100.")
    return args


def main(argv: Optional[Sequence[str]] = None, client: Optional[httpx.Client] = None) -> int:
    args = parse_args(argv)
    try:
        files = collect_files(args.paths)
        questions = load_questions(args.questions, [f.name for f in files]) \
            if args.questions else None
        chunking = load_json_option(args.chunking, "--chunking")
        configs = load_json_option(args.configs, "--configs")
        if chunking is not None and not isinstance(chunking, dict):
            raise CompareError("--chunking must be a JSON object.")
        if configs is not None and not isinstance(configs, list):
            raise CompareError("--configs must be a JSON list.")
        own_client = client is None
        client = client or httpx.Client(base_url=args.url, timeout=args.timeout)
        try:
            comparison = Comparison(Pagelore(client), files, chunking, configs, args.top_k,
                                    args.keep)
            report = comparison.run(questions, args.generate or 0, args.seed, args.instructions,
                                    args.min_chars)
        finally:
            if own_client:
                client.close()
    except CompareError as error:
        log(f"Error: {error}")
        return 1
    if args.save_questions:
        Path(args.save_questions).write_text(json.dumps({"questions": report["questions"]},
                                                        indent=2, ensure_ascii=False))
        log(f"Questions written to {args.save_questions}")
    if args.output:
        Path(args.output).write_text(json.dumps(report, indent=2, ensure_ascii=False))
        log(f"Report written to {args.output}")
    print(format_report(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
