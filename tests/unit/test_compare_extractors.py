"""scripts/compare_extractors.py against a fake Pagelore (httpx.MockTransport)."""
import importlib.util
import json
import re
from pathlib import Path

import httpx
import pytest

from controllers.EvaluationController import normalize_text

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "compare_extractors.py"
spec = importlib.util.spec_from_file_location("compare_extractors", SCRIPT)
compare = importlib.util.module_from_spec(spec)
spec.loader.exec_module(compare)

NATIVE_TEXT = ("Revenue grew twelve percent in the third quarter while costs fell by "
               "three percent across every region of the company")
# Docling reads the same page with a table in Markdown and a hyphenated word.
DOCLING_TEXT = ("## Results\n\nRevenue grew **twelve percent** in the third quarter while "
                "costs fell by three per-\ncent across every region of the company")


# ------------------------- pure helpers -------------------------

def test_normalize_matches_the_server():
    for text in [NATIVE_TEXT, DOCLING_TEXT, "Ünïcode_words, 3.5% & **bold**", "", None]:
        assert compare.normalize(text) == normalize_text(text)


def test_collect_files(tmp_path):
    (tmp_path / "a.pdf").write_bytes(b"x")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "b.docx").write_bytes(b"x")
    (tmp_path / ".hidden").mkdir()
    (tmp_path / ".hidden" / "c.txt").write_text("x")
    assert [p.name for p in compare.collect_files([str(tmp_path)])] == ["a.pdf", "b.docx"]
    (tmp_path / "sub" / "a.pdf").write_bytes(b"y")
    with pytest.raises(compare.CompareError, match="Two files are named 'a.pdf'"):
        compare.collect_files([str(tmp_path)])
    with pytest.raises(compare.CompareError, match="No such file"):
        compare.collect_files([str(tmp_path / "missing")])
    (tmp_path / "docs.zip").write_bytes(b"x")
    with pytest.raises(compare.CompareError, match="Unpack archives"):
        compare.collect_files([str(tmp_path / "docs.zip")])


def test_load_questions(tmp_path):
    path = tmp_path / "q.json"
    path.write_text(json.dumps({"questions": [
        {"query": "How much did revenue grow?",
         "relevant": [{"file": "a.pdf", "text": "twelve percent"}]},
        {"id": "x", "query": "Anything in b?", "relevant": [{"file": "b.pdf"}]}]}))
    questions = compare.load_questions(str(path), ["a.pdf", "b.pdf"])
    assert questions == [
        {"id": "q1", "query": "How much did revenue grow?",
         "relevant": [{"file": "a.pdf", "text": "twelve percent"}]},
        {"id": "x", "query": "Anything in b?", "relevant": [{"file": "b.pdf"}]}]
    with pytest.raises(compare.CompareError, match="among the files given"):
        compare.load_questions(str(path), ["a.pdf"])
    with pytest.raises(compare.CompareError, match="needs a query"):
        compare.load_questions('[{"relevant": [{"file": "a.pdf"}]}]', ["a.pdf"])
    with pytest.raises(compare.CompareError, match="ids must be unique"):
        compare.load_questions('[{"id": "a", "query": "x", "relevant": [{"file": "a.pdf"}]},'
                               ' {"id": "a", "query": "y", "relevant": [{"file": "a.pdf"}]}]',
                               ["a.pdf"])
    with pytest.raises(compare.CompareError, match="not valid JSON"):
        compare.load_questions("{oops", ["a.pdf"])


# ------------------------- a fake server -------------------------

# The passage words the fake LLM gives as answers, per extractor: one both
# extractions contain, one only the native text has, and none.
ANSWERS = {"native": ["Revenue grew twelve percent", "fell by three percent", None],
           "docling": ["twelve percent in the third quarter"]}

class FakePagelore:
    """Enough of the API for the script: two extractors that read a file
    differently, question writing and an evaluation that matches quotes as
    the server does."""

    def __init__(self, docling_available=True, docling_fails=()):
        self.docling_available = docling_available
        self.docling_fails = set(docling_fails)
        self.projects = {}
        self.documents = {}
        self.deleted = []
        self.evaluated = {}
        self.generated = []
        self.next_id = 1

    def new_id(self):
        self.next_id += 1
        return self.next_id

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/v1")
        method = request.method
        if (method, path) == ("GET", "/data/file-types"):
            return httpx.Response(200, json={"file_types": [
                {"loader": "PDF", "available": True, "missing": []},
                {"loader": "DOCLING", "available": self.docling_available,
                 "missing": [] if self.docling_available else ["docling"]}]})
        if (method, path) == ("POST", "/projects"):
            body = json.loads(request.content)
            project_id = self.new_id()
            self.projects[project_id] = body
            return httpx.Response(201, json={"project_id": project_id,
                                             "project_name": body["project_name"]})
        match = re.fullmatch(r"/projects/(\d+)(/.*)?", path)
        project_id, rest = int(match.group(1)), match.group(2) or ""
        extractor = self.projects[project_id]["chunking"]["extractor"]
        if method == "DELETE" and not rest:
            self.deleted.append(project_id)
            return httpx.Response(204)
        if (method, rest) == ("POST", "/documents"):
            name = re.search(rb'filename="([^"]+)"', request.content).group(1).decode()
            fell_back = extractor == "docling" and name in self.docling_fails
            text = DOCLING_TEXT if extractor == "docling" and not fell_back else NATIVE_TEXT
            document_id = self.new_id()
            self.documents[document_id] = {"project_id": project_id, "file_name": name,
                                           "text": text}
            metadata = {"page_count": 1, "extractor": extractor}
            if fell_back:
                metadata["docling_error"] = "Docling could not convert the file: boom"
            return httpx.Response(200, json={"results": [{
                "file_name": name, "status": "indexed", "message": None,
                "document": {"document_id": document_id, "chunk_count": 1,
                             "loader": "DOCLING" if text is DOCLING_TEXT else "PDF",
                             "document_metadata": metadata}}]})
        match = re.fullmatch(r"/documents/(\d+)", rest)
        if method == "GET" and match:
            document = self.documents[int(match.group(1))]
            return httpx.Response(200, json={"sections": [{"text": document["text"]}]})
        if (method, rest) == ("POST", "/evaluation/questions"):
            body = json.loads(request.content)
            self.generated.append(body)
            count = body["count"]
            document_id = next(i for i, d in self.documents.items()
                               if d["project_id"] == project_id)
            answers = ANSWERS[extractor]
            return httpx.Response(200, json={"warnings": [], "questions": [
                {"id": f"g{n}", "query": f"Question {n} on revenue?",
                 "source": {"chunk_id": document_id * 100, "document_id": document_id,
                            "file_name": self.documents[document_id]["file_name"],
                            "answer": answers[n % len(answers)]}}
                for n in range(count)]})
        if (method, rest) == ("POST", "/evaluate"):
            body = json.loads(request.content)
            self.evaluated[extractor] = body
            return httpx.Response(200, json=self.evaluate(body))
        return httpx.Response(404, json={"detail": f"no route {method} {path}"})

    def evaluate(self, body):
        details = []
        for question in body["questions"]:
            item = question["relevant"][0]
            text = normalize_text(self.documents[item["document_id"]]["text"])
            hit = "text" not in item or compare.contains(text, normalize_text(item["text"]))
            details.append({"id": question["id"], "hit": hit})
        rate = sum(d["hit"] for d in details) / len(details)
        metrics = {name: rate for name in compare.METRICS}
        configs = body.get("configs") or [{"name": "hybrid", "options": {"mode": "hybrid"}}]
        return {"warnings": [], "configs": [
            {"name": c["name"], "options": c["options"], "metrics": metrics,
             "details": details} for c in configs]}


def run(server, tmp_path, *args):
    for name in ("a.pdf", "b.pdf"):
        (tmp_path / name).write_bytes(b"%PDF fake")
    client = httpx.Client(transport=httpx.MockTransport(server), base_url="http://test")
    return compare.main([str(tmp_path / "a.pdf"), str(tmp_path / "b.pdf"), *args],
                        client=client)


def test_compares_with_your_questions(tmp_path, capsys):
    server = FakePagelore()
    questions = tmp_path / "q.json"
    questions.write_text(json.dumps([
        # Both extractions have these words.
        {"query": "Revenue growth?", "relevant": [{"file": "a.pdf", "text": "Revenue grew "
                                                                             "twelve percent"}]},
        # Only the native one: Docling hyphenated "percent".
        {"query": "Cost change?", "relevant": [{"file": "b.pdf", "text": "three percent"}]},
        {"query": "Anything?", "relevant": [{"file": "b.pdf"}]}]))
    output = tmp_path / "report.json"
    assert run(server, tmp_path, "--questions", str(questions), "--output", str(output),
               "--chunking", '{"chunk_size": 300, "extractor": "native"}') == 0

    chunking = {p["chunking"]["extractor"]: p["chunking"] for p in server.projects.values()}
    assert chunking == {"native": {"chunk_size": 300, "extractor": "native"},
                        "docling": {"chunk_size": 300, "extractor": "docling"}}
    assert sorted(server.deleted) == sorted(server.projects)
    for extractor in compare.EXTRACTORS:
        sent = server.evaluated[extractor]
        assert sent["details"] == "all" and sent["top_k"] == 5
        own = {i for i, d in server.documents.items()
               if server.projects[d["project_id"]]["chunking"]["extractor"] == extractor}
        assert all(q["relevant"][0]["document_id"] in own for q in sent["questions"])

    report = json.loads(output.read_text())
    config = report["configs"][0]
    assert config["metrics"]["native"]["hit_rate"] == 1
    assert config["metrics"]["docling"]["hit_rate"] == pytest.approx(2 / 3)
    assert [q["id"] for q in config["only_found_by"]["native"]] == ["q2"]
    assert config["only_found_by"]["docling"] == []
    printed = capsys.readouterr().out
    assert "Higher nDCG: hybrid: native" in printed
    assert "only native: Cost change?" in printed
    assert '      answer: "three percent"\n' in printed  # yours: not checked against the other
    assert config["only_found_by"]["native"][0]["answer"] == "three percent"


def test_generated_questions_come_from_both_and_are_saved(tmp_path, capsys):
    server = FakePagelore()
    saved = tmp_path / "saved.json"
    assert run(server, tmp_path, "--generate", "5", "--min-chars", "50",
               "--save-questions", str(saved)) == 0
    assert [(b["count"], b["min_chars"], b["seed"]) for b in server.generated] == \
        [(3, 50, 1), (2, 50, 1)]
    questions = json.loads(saved.read_text())["questions"]
    # The native question without an answer is left out.
    assert [(q["origin"], q["relevant"][0]["text"], q["quote_in_other"]) for q in questions] == [
        ("native", "Revenue grew twelve percent", True),
        ("native", "fell by three percent", False),
        ("docling", "twelve percent in the third quarter", True),
        ("docling", "twelve percent in the third quarter", True)]
    printed = capsys.readouterr().out
    assert "1 question(s) written from native chunks were left out" in printed
    assert "1 answer quote(s) were not found word for word" in printed
    # The saved set runs again as --questions.
    assert run(FakePagelore(), tmp_path, "--questions", str(saved)) == 0


def test_reports_docling_fallbacks(tmp_path, capsys):
    server = FakePagelore(docling_fails={"b.pdf"})
    questions = '[{"query": "Revenue?", "relevant": [{"file": "a.pdf"}]}]'
    assert run(server, tmp_path, "--questions", questions) == 0
    printed = capsys.readouterr().out
    assert "fell back to native" in printed
    assert "b.pdf: Docling failed, so the native loader read it" in printed


def test_needs_docling_on_the_server(tmp_path, capsys):
    server = FakePagelore(docling_available=False)
    assert run(server, tmp_path, "--generate", "2") == 1
    assert "Docling is not installed on the server: docling" in capsys.readouterr().err
    assert server.projects == {}


def test_deletes_the_projects_when_it_fails(tmp_path, capsys):
    server = FakePagelore()

    def no_llm(request):
        if request.url.path.endswith("/evaluation/questions"):
            return httpx.Response(409, json={"detail": "No LLM"})
        return server(request)

    for name in ("a.pdf", "b.pdf"):
        (tmp_path / name).write_bytes(b"%PDF fake")
    client = httpx.Client(transport=httpx.MockTransport(no_llm), base_url="http://test")
    assert compare.main([str(tmp_path), "--generate", "2"], client=client) == 1
    assert "no LLM to write questions" in capsys.readouterr().err
    assert len(server.deleted) == 2


def test_says_to_raise_the_timeout(tmp_path, capsys):
    server = FakePagelore()

    def slow_llm(request):
        if request.url.path.endswith("/evaluation/questions"):
            raise httpx.ReadTimeout("timed out", request=request)
        return server(request)

    (tmp_path / "a.pdf").write_bytes(b"%PDF fake")
    client = httpx.Client(transport=httpx.MockTransport(slow_llm), base_url="http://test",
                          timeout=30)
    assert compare.main([str(tmp_path), "--generate", "2"], client=client) == 1
    assert "no reply within --timeout 30s" in capsys.readouterr().err
    assert len(server.deleted) == 2


def test_keep(tmp_path):
    server = FakePagelore()
    assert run(server, tmp_path, "--questions",
               '[{"query": "q", "relevant": [{"file": "a.pdf"}]}]', "--keep") == 0
    assert server.deleted == []
