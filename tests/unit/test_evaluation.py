"""Retrieval evaluation: the metrics, the request schema, the controller
with fake models / retrieval, and the API (no database, no network)."""
import math
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from controllers.EvaluationController import (EvaluationController, GoldItem, Retrieved,
                                              covers, interleave_by_document, percentile,
                                              retrieved_from_result, score_ranking,
                                              spans_overlap)
from controllers.LLMController import LLMNotConfiguredError
from fakes import make_fake_llm
from routes.schemas.evaluation import EvaluateRequest, RelevantItem
from utils.config import Settings


def item(document_id=1, chunk_ids=(1,), spans=((0, 100),), text=""):
    return Retrieved(document_id, frozenset(chunk_ids), tuple(spans), text)


# ------------------------- metrics -------------------------

def test_spans_overlap():
    assert spans_overlap((0, 100), (50, 150), 0.5)
    assert not spans_overlap((0, 100), (60, 160), 0.5)
    assert spans_overlap((0, 1000), (100, 150), 1.0)  # the shorter one is inside
    assert not spans_overlap((0, 100), (100, 200), 0.01)


def test_covers():
    result = item(document_id=2, chunk_ids=(7, 8), spans=((0, 100), (200, 300)),
                  text="the quick brown fox")
    assert covers(GoldItem(chunk_id=8), result, 0.5)
    assert not covers(GoldItem(chunk_id=9, document_id=3), result, 0.5)
    assert covers(GoldItem(document_id=2), result, 0.5)
    assert not covers(GoldItem(document_id=3), result, 0.5)
    assert covers(GoldItem(document_id=2, char_start=220, char_end=290), result, 0.5)
    assert not covers(GoldItem(document_id=2, char_start=120, char_end=180), result, 0.5)
    assert not covers(GoldItem(document_id=3, char_start=0, char_end=100), result, 0.5)
    assert covers(GoldItem(text="quick brown"), result, 0.5)
    assert not covers(GoldItem(text="quick brown", document_id=3), result, 0.5)
    assert not covers(GoldItem(text="lazy dog"), result, 0.5)
    assert not covers(GoldItem(text="uick brown"), result, 0.5)  # whole words only


def test_quotes_ignore_formatting():
    from controllers.EvaluationController import contains_quote, normalize_text

    markdown = normalize_text("| Region | **Q1** |\n|---|---|\n| EMEA | 1,200 |\n## my_product_line")
    assert markdown == "region q1 emea 1 200 my product line"
    assert contains_quote(markdown, normalize_text("Q1 EMEA 1,200"))
    assert contains_quote(markdown, normalize_text("My product-line"))
    assert not contains_quote(markdown, normalize_text("EMEA 1,20"))
    assert not contains_quote(markdown, "")
    assert normalize_text("Revenue: grew 12%.") == "revenue grew 12"
    # A chunk id that is gone (no document known) covers nothing else.
    assert not covers(GoldItem(chunk_id=99), item(), 0.5)


def test_score_ranking_single_gold():
    gold = [GoldItem(document_id=1, char_start=500, char_end=600)]
    ranking = [item(spans=((0, 100),)), item(spans=((480, 620),)), item(spans=((550, 650),))]
    score = score_ranking(gold, ranking, k=3, min_overlap=0.5)
    assert score["hit"] and score["first_relevant_rank"] == 2
    assert score["reciprocal_rank"] == 0.5 and score["recall"] == 1.0
    assert score["relevant"] == [False, True, True]
    assert score["precision"] == pytest.approx(2 / 3)
    # The gold item is credited once: ideal is one result at rank 1.
    assert score["ndcg"] == pytest.approx(1 / math.log2(3))


def test_score_ranking_multiple_golds_and_misses():
    golds = [GoldItem(chunk_id=1), GoldItem(chunk_id=2)]
    perfect = score_ranking(golds, [item(chunk_ids=(1,)), item(chunk_ids=(2,))], 5, 0.5)
    assert perfect["ndcg"] == pytest.approx(1.0) and perfect["precision"] == 0.4
    half = score_ranking(golds, [item(chunk_ids=(3,)), item(chunk_ids=(2,))], 5, 0.5)
    assert half["recall"] == 0.5 and half["reciprocal_rank"] == 0.5
    assert half["ndcg"] == pytest.approx((1 / math.log2(3)) / (1 + 1 / math.log2(3)))
    # A parent covering both golds at rank 1 is perfect.
    assert score_ranking(golds, [item(chunk_ids=(1, 2))], 5, 0.5)["ndcg"] == pytest.approx(1)
    miss = score_ranking(golds, [], 5, 0.5)
    assert not miss["hit"] and miss["first_relevant_rank"] is None
    assert (miss["ndcg"], miss["recall"], miss["precision"]) == (0.0, 0.0, 0.0)


def test_score_ranking_cuts_at_k():
    gold = [GoldItem(chunk_id=5)]
    ranking = [item(chunk_ids=(i,)) for i in range(1, 7)]
    assert not score_ranking(gold, ranking, 4, 0.5)["hit"]
    assert score_ranking(gold, ranking, 5, 0.5)["first_relevant_rank"] == 5


def test_percentile():
    assert percentile([], 95) == 0.0
    assert percentile([3.0], 95) == 3.0
    assert percentile([1, 2, 3, 4, 5], 50) == 3
    assert percentile([0, 10], 95) == pytest.approx(9.5)


def test_interleave_by_document():
    pairs = [(i, 1) for i in range(1, 9)] + [(i, 2) for i in range(9, 11)] + [(11, 3)]
    order = interleave_by_document(pairs, seed=7)
    assert sorted(order) == list(range(1, 12))
    assert order == interleave_by_document(pairs, seed=7)
    documents = {c: d for c, d in pairs}
    assert {documents[c] for c in order[:3]} == {1, 2, 3}  # one from each first
    assert interleave_by_document([], seed=1) == []


def test_retrieved_from_result():
    result = {"chunk_id": 10, "document_id": 3, "metadata": {"char_start": 0, "char_end": 900},
              "text": "Parent TEXT", "context": None,
              "matches": [{"chunk_id": 11, "metadata": {"char_start": 100, "char_end": 200}},
                          {"chunk_id": 12, "metadata": {}}]}
    retrieved = retrieved_from_result(result)
    assert retrieved.document_id == 3 and retrieved.chunk_ids == {10, 11, 12}
    assert retrieved.spans == ((0, 900), (100, 200)) and retrieved.text == "parent text"
    with_neighbors = retrieved_from_result({**result, "context": "Before. Parent text. After."})
    assert with_neighbors.text == "before parent text after"


# ------------------------- schema -------------------------

QUESTION = {"query": "What grew?", "relevant": [{"chunk_id": 1}]}


def test_default_configs():
    request = EvaluateRequest(questions=[QUESTION])
    names = [name for name, _, _ in request.resolved_configs()]
    assert names == ["vector", "keyword", "hybrid"]
    assert [options.mode for _, _, options in request.resolved_configs()] == names
    assert all(options.top_k == 5 for _, _, options in request.resolved_configs())


def test_config_validation():
    with pytest.raises(ValidationError, match="unique"):
        EvaluateRequest(questions=[QUESTION], configs=[{"name": "a"}, {"name": "a"}])
    with pytest.raises(ValidationError, match="unknown option"):
        EvaluateRequest(questions=[QUESTION], configs=[{"name": "a", "options": {"bogus": 1}}])
    with pytest.raises(ValidationError, match="unknown option"):
        EvaluateRequest(questions=[QUESTION], configs=[{"name": "a", "options": {"top_k": 3}}])
    with pytest.raises(ValidationError, match="Config 'bad'"):
        EvaluateRequest(questions=[QUESTION], configs=[{"name": "bad",
                                                        "options": {"mode": "nope"}}])
    request = EvaluateRequest(questions=[QUESTION], top_k=3,
                              configs=[{"name": "h", "options": {"mode": "hybrid",
                                                                  "alpha": 0.3}}])
    (name, raw, options), = request.resolved_configs()
    assert raw == {"mode": "hybrid", "alpha": 0.3} and options.top_k == 3
    assert request.config_users() == [None]


def test_config_user_is_kept():
    request = EvaluateRequest(questions=[QUESTION], configs=[
        {"name": "everyone", "options": {"mode": "vector"}},
        {"name": "ana", "options": {"mode": "vector",
                                    "user": {"id": "ana@acme.com", "groups": ["legal"]}}}])
    everyone, ana = request.config_users()
    assert everyone is None
    assert ana.id == "ana@acme.com" and ana.groups == ["legal"]


def test_relevant_item_validation():
    RelevantItem(document_id=1, char_start=0, char_end=10)
    RelevantItem(text="a quote")
    for bad in ({}, {"document_id": 1, "char_start": 0}, {"char_start": 0, "char_end": 5},
                {"document_id": 1, "char_start": 5, "char_end": 5},
                {"document_id": 1, "char_start": 0, "char_end": 5, "text": "x"}):
        with pytest.raises(ValidationError):
            RelevantItem(**bad)


def test_generated_questions_can_be_sent_back():
    question = {**QUESTION, "id": "q1", "source": {"chunk_id": 1, "excerpt": "..."}}
    assert EvaluateRequest(questions=[question]).questions[0].source["chunk_id"] == 1


# ------------------------- controller -------------------------

def chunk(chunk_id, document_id, start, end, text="x" * 400):
    return SimpleNamespace(chunk_id=chunk_id, document_id=document_id, chunk_index=chunk_id,
                           chunk_text=text, chunk_metadata={"char_start": start,
                                                            "char_end": end, "page_start": 2,
                                                            "page_end": 2})


CHUNKS = {1: chunk(1, 1, 0, 300), 2: chunk(2, 1, 300, 600), 3: chunk(3, 2, 0, 300)}


class FakeRetrieval:
    """Returns the chunks given per query, as retrieval results."""

    def __init__(self, rankings):
        self.rankings = rankings
        self.calls, self.embedded, self.viewers = [], [], []
        self.chunk_model = SimpleNamespace(
            get_chunks=lambda ids, project_id=None: [CHUNKS[i] for i in ids if i in CHUNKS],
            get_sample_chunk_ids=lambda project_id, document_ids, min_chars: [
                (c.chunk_id, c.document_id) for c in CHUNKS.values()])
        self.document_model = SimpleNamespace(
            app_settings=Settings.model_construct(LLM_CONCURRENCY=2),
            get_documents=lambda ids: [SimpleNamespace(document_id=i, file_name=f"doc{i}.pdf")
                                       for i in ids])
        self.project_model = SimpleNamespace(
            get_project=lambda project_id: SimpleNamespace() if project_id == 1 else None)

    def _query_vector(self, query, vector):
        self.embedded.append(query)
        return [0.1, 0.2]

    def retrieve_sync(self, project_ids, query, vector, options, viewer=None):
        self.calls.append((query, vector, options.mode))
        self.viewers.append(viewer)
        ids = self.rankings.get((query, options.mode), [])
        return {"warnings": ["w"] if options.mode == "keyword" else [], "results": [
            {"rank": rank, "score": 1.0 / rank, "chunk_id": i, "document_id":
             CHUNKS[i].document_id, "metadata": CHUNKS[i].chunk_metadata,
             "text": CHUNKS[i].chunk_text, "file_name": "doc.pdf", "citation": "doc.pdf, p. 2"}
            for rank, i in enumerate(ids, start=1)]}


def test_evaluate():
    retrieval = FakeRetrieval({("q one", "vector"): [3, 1], ("q one", "keyword"): [1],
                               ("q two", "vector"): [2], ("q two", "keyword"): [3]})
    controller = EvaluationController(retrieval)
    questions = [{"id": "a", "query": "q one", "relevant": [{"chunk_id": 1}]},
                 {"query": "q two", "relevant": [{"document_id": 1, "char_start": 320,
                                                  "char_end": 580}, {"chunk_id": 404}]}]
    request = EvaluateRequest(questions=questions, top_k=2, configs=[
        {"name": "v", "options": {"mode": "vector"}}, {"name": "k", "options": {"mode": "keyword"}}])
    report = controller.evaluate_sync(1, [q.model_dump() for q in request.questions],
                                      request.resolved_configs(), 2, 0.5, "misses")
    assert retrieval.embedded == ["q one", "q two"]  # once per question
    assert ("q one", None, "keyword") in retrieval.calls
    assert ("q one", [0.1, 0.2], "vector") in retrieval.calls
    vector, keyword = report["configs"]
    assert vector["metrics"]["hit_rate"] == 1.0 and vector["metrics"]["mrr"] == 0.75
    assert vector["metrics"]["recall"] == 0.75 and vector["details"] == []
    assert keyword["metrics"]["hit_rate"] == 0.5 and keyword["warnings"] == ["w"]
    miss, = keyword["details"]
    assert miss["id"] == "q2" and not miss["hit"] and miss["results"][0]["relevant"] is False
    assert report["best"] == "v" and report["question_count"] == 2
    assert "404" in report["warnings"][0]

    every = controller.evaluate_sync(1, [q.model_dump() for q in request.questions],
                                     request.resolved_configs(), 2, 0.5, "all")
    assert len(every["configs"][0]["details"]) == 2
    none = controller.evaluate_sync(1, [q.model_dump() for q in request.questions],
                                    request.resolved_configs(), 2, 0.5, "none")
    assert "details" not in none["configs"][0]


def test_evaluate_keyword_only_embeds_nothing():
    retrieval = FakeRetrieval({})
    request = EvaluateRequest(questions=[QUESTION], configs=[{"name": "k", "options": {
        "mode": "keyword"}}])
    EvaluationController(retrieval).evaluate_sync(
        1, [q.model_dump() for q in request.questions], request.resolved_configs(), 5)
    assert retrieval.embedded == []


def test_generate_questions():
    llm = make_fake_llm(['{"question": "How did it grow?"}', '{"question": ""}',
                         '{"question": "  Who  sold it? "}'])
    controller = EvaluationController(FakeRetrieval({}), llm_client=llm)
    result = controller.generate_questions_sync(1, count=3, seed=1, instructions="Be brief.")
    assert result["requested"] == 3 and result["skipped"] == 1
    assert len(result["questions"]) == 2 and result["model"] == "fake-llm"
    assert (result["input_tokens"], result["output_tokens"]) == (30, 15)
    assert any("nothing to ask" in w for w in result["warnings"])
    queries = {q["query"] for q in result["questions"]}
    assert queries <= {"How did it grow?", "Who sold it?"}
    first = result["questions"][0]
    assert first["id"] == "q1" and set(first["relevant"][0]) == {"document_id", "char_start",
                                                                  "char_end"}
    assert first["source"]["excerpt"].endswith("...")
    assert first["source"]["citation"].startswith("doc")
    assert "- Be brief." in llm.requests[0].messages[-1].content
    # What comes back is a valid evaluation request.
    EvaluateRequest(questions=result["questions"])


def test_generated_answers_are_the_passage_words():
    passage = chunk(9, 1, 0, 80, text="Revenue grew **12 percent** in Q3,\nled by EMEA.")
    replies = ['{"question": "How much did revenue grow?", "answer": "grew 12 Percent"}',
               '{"question": "Who led?", "answer": "the EMEA region"}',  # not its words
               '{"question": "When?"}']
    controller = EvaluationController(FakeRetrieval({}), llm_client=make_fake_llm(replies))
    answers = [controller._question_for(passage, "doc1.pdf", None)[1] for _ in replies]
    assert answers == ["grew 12 Percent", None, None]
    question = controller._question(1, "How much?", passage, "doc1.pdf", answers[0])
    assert question["source"]["answer"] == "grew 12 Percent"
    EvaluateRequest(questions=[question])


def test_generate_questions_survive_a_failed_chunk():
    from stores.llm.LLMInterface import LLMError

    controller = EvaluationController(FakeRetrieval({}), llm_client=make_fake_llm())

    def question_for(chunk, file_name, instructions):
        if chunk.chunk_id == 3:  # the only chunk of its document: always in the first batch
            raise LLMError("cut at max_tokens")
        return f"Question {chunk.chunk_id}?", None, 10, 5

    controller._question_for = question_for
    result = controller.generate_questions_sync(1, count=2, seed=1)
    assert sorted(q["query"] for q in result["questions"]) == ["Question 1?", "Question 2?"]
    assert any("failed on 1 chunk(s), so other chunks" in w for w in result["warnings"])

    many = controller.generate_questions_sync(1, count=3, seed=1)
    assert len(many["questions"]) == 2
    assert any("fewer questions" in w for w in many["warnings"])

    # Every reply failing means the LLM itself is broken: say so.
    def broken(chunk, file_name, instructions):
        raise LLMError("unreachable")

    controller._question_for = broken
    with pytest.raises(LLMError, match="unreachable"):
        controller.generate_questions_sync(1, count=2, seed=1)


def test_generate_questions_errors():
    with pytest.raises(LLMNotConfiguredError):
        EvaluationController(FakeRetrieval({})).generate_questions_sync(1)
    retrieval = FakeRetrieval({})
    retrieval.chunk_model.get_sample_chunk_ids = lambda *args: []
    with pytest.raises(ValueError, match="no indexed chunks"):
        EvaluationController(retrieval, make_fake_llm()).generate_questions_sync(1)
    from controllers.ProjectController import ProjectNotFoundError
    with pytest.raises(ProjectNotFoundError):
        EvaluationController(FakeRetrieval({}), make_fake_llm()).generate_questions_sync(2)


# ------------------------- API -------------------------

@pytest.fixture
def app():
    import main

    yield main.app
    main.app.dependency_overrides.clear()


class FakeAccess:
    """Resolves a request's user to a viewer, as AccessController does
    (without stored groups)."""

    async def viewer(self, principal, user_id=None, groups=None):
        if user_id is None and groups is None:
            return None
        return SimpleNamespace(user_id=user_id, groups=tuple(groups or ()))


def use_controller(app, controller):
    from routes.dependencies import get_access_controller, get_evaluation_controller

    app.dependency_overrides[get_evaluation_controller] = lambda: controller
    app.dependency_overrides[get_access_controller] = lambda: FakeAccess()


def test_api_questions_without_an_llm(app):
    use_controller(app, EvaluationController(FakeRetrieval({})))
    response = TestClient(app).post("/api/v1/projects/1/evaluation/questions", json={})
    assert response.status_code == 409 and "LLM_PROVIDER" in response.json()["detail"]


def test_api_questions_and_evaluate(app):
    use_controller(app, EvaluationController(
        FakeRetrieval({("Q?", "vector"): [1, 2, 3]}), make_fake_llm(['{"question": "Q?"}'])))
    client = TestClient(app)
    generated = client.post("/api/v1/projects/1/evaluation/questions", json={"count": 1})
    assert generated.status_code == 200, generated.text
    questions = generated.json()["questions"]
    response = client.post("/api/v1/projects/1/evaluate", json={
        "questions": questions, "configs": [{"name": "v", "options": {"mode": "vector"}}]})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["best"] == "v" and body["configs"][0]["metrics"]["hit_rate"] == 1.0
    assert "details" in body["configs"][0]
    assert client.post("/api/v1/projects/2/evaluate",
                       json={"questions": questions}).status_code == 404


def test_api_rejects_a_bad_config(app):
    use_controller(app, EvaluationController(FakeRetrieval({})))
    response = TestClient(app).post("/api/v1/projects/1/evaluate", json={
        "questions": [QUESTION], "configs": [{"name": "x", "options": {"query": "q"}}]})
    assert response.status_code == 422 and "unknown option" in response.text


def test_api_evaluates_each_config_as_its_user(app):
    retrieval = FakeRetrieval({("Q?", "vector"): [1]})
    use_controller(app, EvaluationController(retrieval))
    question = {"query": "Q?", "relevant": [{"chunk_id": 1}]}
    response = TestClient(app).post("/api/v1/projects/1/evaluate", json={
        "questions": [question],
        "configs": [{"name": "everyone", "options": {"mode": "vector"}},
                    {"name": "ana", "options": {"mode": "vector",
                                                "user": {"id": "ana@acme.com"}}}]})
    assert response.status_code == 200, response.text
    everyone, ana = retrieval.viewers
    assert everyone is None
    assert ana.user_id == "ana@acme.com"
    assert response.json()["configs"][1]["options"]["user"] == {"id": "ana@acme.com"}
