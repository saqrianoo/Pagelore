"""The compact keyword index: it finds the same chunks as the full-text
index, with BM25 scores, whatever was merged, deleted, processed again or
filtered since."""
import math
import random
import sys
import threading
from collections import Counter

import pytest
from sqlalchemy import text

from models import ChunkModel, KeywordIndexModel, ProjectModel
from models.KeywordIndexModel import SEGMENT_SIZE

WORDS = ("alpha beta gamma delta engine turbine valve pressure manual report budget "
         "invoice travel hotel booking القاهرة المدرسة المستشفى الحجز الفنادق").split()


@pytest.fixture
def index(app_env):
    """Merges whatever waits, however little."""
    return KeywordIndexModel.create_instance(app_env.app.state.db_client, merge_chunks=1)


@pytest.fixture
def chunks(app_env):
    return ChunkModel.create_instance(app_env.app.state.db_client)


@pytest.fixture
def full_text(app_env):
    """Searches without the compact index."""
    model = ChunkModel.create_instance(app_env.app.state.db_client)
    model.keyword_index = KeywordIndexModel.create_instance(app_env.app.state.db_client,
                                                            merge_chunks=0)
    return model


def rows(api, statement, **params):
    """Runs (and commits) a statement; its rows."""
    with api.env.engine.begin() as connection:
        result = connection.execute(text(statement), params)
        return result.all() if result.returns_rows else []


def add_document(api, chunk_model, project_id, name, texts, pages=False):
    """An indexed document with these chunks, without vectors."""
    document_id = rows(
        api, "INSERT INTO documents (project_id, file_name, file_size, file_hash, status, "
        "chunk_count) VALUES (:p, :n, 1, :n, 'indexed', :c) RETURNING document_id",
        p=project_id, n=name, c=len(texts))[0][0]
    ids = chunk_model.insert_many_chunks(project_id, document_id, [
        {"chunk_index": i, "chunk_text": t,
         "chunk_metadata": {"page_start": i + 1, "page_end": i + 1} if pages else None}
        for i, t in enumerate(texts)])
    return document_id, ids


def random_texts(rng, count):
    return [" ".join(rng.choices(WORDS, weights=range(len(WORDS), 0, -1),
                                 k=rng.randint(3, 40))) for _ in range(count)]


def fill(api, chunk_model, project_id, documents=12, seed=1, pages=False):
    rng = random.Random(seed)
    return dict(add_document(api, chunk_model, project_id, f"{seed}-{i}.md",
                             random_texts(rng, rng.randint(1, 8)), pages)
                for i in range(documents))


def reference(api, project_ids, terms, only=None):
    """BM25 in plain Python over the chunks of indexed documents, with the
    average length of the whole project."""
    found = rows(api, "SELECT c.chunk_id, c.document_id, t.lexeme, "
                 "coalesce(cardinality(t.positions), 1), length(c.search_vector) "
                 "FROM chunks c JOIN documents d USING (document_id), "
                 "unnest(c.search_vector) t WHERE c.project_id = ANY(:p) "
                 "AND d.status = 'indexed'", p=list(project_ids))
    lengths = {row[0]: row[4] for row in found}
    average = sum(lengths.values()) / len(lengths)
    if only is not None:
        found = [row for row in found if row[1] in only]
    total = len({row[0] for row in found})
    holding = Counter(row[2] for row in found if row[2] in terms)
    scores = Counter()
    for chunk_id, _, lexeme, tf, length in found:
        if lexeme in holding:
            n = holding[lexeme]
            scores[chunk_id] += math.log(1 + (total - n + 0.5) / (n + 0.5)) * tf * 2.2 / (
                tf + 1.2 * (0.25 + 0.75 * length / average))
    return dict(scores)


QUERIES = ("alpha", "turbine valve", "hotel booking budget القاهرة", "المدرسه المستشفي",
           "nothing here")


def agree(api, chunks, full_text, project_ids, queries=QUERIES, language="arabic_english",
          scores=True, **options):
    """Both find the same chunks; scores are BM25's within rounding."""
    found = 0
    for query in queries:
        compact, terms = chunks.keyword_search(project_ids, query, language, 1000, **options)
        plain, _ = full_text.keyword_search(project_ids, query, language, 1000, **options)
        assert {i for i, _ in compact} == {i for i, _ in plain}, (query, options)
        assert len({i for i, _ in compact}) == len(compact)
        assert compact == sorted(compact, key=lambda hit: (-hit[1], hit[0]))
        if scores:
            expected = reference(api, project_ids, terms, options.get("document_ids"))
            for chunk_id, score in compact:
                assert score == pytest.approx(expected[chunk_id], rel=0.02, abs=0.02), query
        # A small limit returns the head of the same list.
        assert chunks.keyword_search(project_ids, query, language, 3, **options)[0] == \
            compact[:3]
        found += len(compact)
    return found


def merged_documents(api):
    return {row[0] for row in rows(
        api, "SELECT document_id FROM documents WHERE keyword_merged")}


def test_same_chunks_and_scores(api, index, chunks, full_text):
    pid = api.create_project("one")["project_id"]
    fill(api, chunks, pid, documents=40)
    count = api.chunk_count(pid)
    assert index.merge_waiting() == count
    assert index.merge_waiting() == 0  # nothing left
    assert agree(api, chunks, full_text, [pid]) > 50

    # New documents are found before they are merged, and once after.
    fill(api, chunks, pid, documents=10, seed=2)
    assert 0 < len(merged_documents(api)) < 50
    agree(api, chunks, full_text, [pid])
    assert index.merge_waiting() == api.chunk_count(pid) - count
    agree(api, chunks, full_text, [pid])
    stored = rows(api, "SELECT sum(chunk_count), sum(length(documents)) / 8 "
                       "FROM keyword_segments")[0]
    assert tuple(stored) == (api.chunk_count(pid), api.chunk_count(pid))


def test_match_all_phrases_and_exclusions(api, index, chunks, full_text):
    pid = api.create_project("one")["project_id"]
    fill(api, chunks, pid, documents=40)
    index.merge_waiting()
    fill(api, chunks, pid, documents=5, seed=3)  # waiting
    queries = ("alpha beta", '"alpha beta"', "alpha -beta", '"engine turbine" or hotel',
               'alpha -"beta gamma"', "hotel or booking budget", "-alpha", "المدرسه المستشفي",
               "القاهرة -الفنادق", 'gamma "alpha beta" -hotel', "alpha it's \\ 'beta", "e-mail")
    assert agree(api, chunks, full_text, [pid], queries, scores=False, match="all") > 100


def test_filters(api, index, chunks, full_text, monkeypatch):
    pid = api.create_project("one")["project_id"]
    documents = fill(api, chunks, pid, documents=40, pages=True)
    index.merge_waiting()
    documents.update(fill(api, chunks, pid, documents=5, seed=3, pages=True))
    some = sorted(documents)[::3]
    # Few chunks are read directly; then the same through the index.
    for scan_chunks in (2000, 0):
        monkeypatch.setattr(sys.modules["models.KeywordIndexModel"], "SCAN_CHUNKS", scan_chunks)
        assert agree(api, chunks, full_text, [pid], document_ids=some) > 20
        found, _ = chunks.keyword_search([pid], "alpha", "arabic_english", 1000,
                                         document_ids=some)
        assert {i for i, _ in found} <= {i for d in some for i in documents[d]}
        assert chunks.keyword_search([pid], "alpha", "arabic_english", 10,
                                     document_ids=[999999])[0] == []
        agree(api, chunks, full_text, [pid], scores=False, document_ids=some, match="all")
        agree(api, chunks, full_text, [pid], scores=False, page_from=2, page_to=3,
              document_ids=some)
    assert agree(api, chunks, full_text, [pid], scores=False, page_from=2, page_to=3) > 10
    # No more than the pages asked for, however many chunks score higher.
    assert len(chunks.keyword_search([pid], "alpha", "arabic_english", 2, page_from=8)[0]) \
        == min(2, len(full_text.keyword_search([pid], "alpha", "arabic_english", 2,
                                               page_from=8)[0]))


def test_several_projects(api, index, chunks, full_text):
    first, second, third = (api.create_project(n)["project_id"] for n in ("a", "b", "c"))
    for seed, pid in enumerate((first, second, first, second), 1):
        fill(api, chunks, pid, seed=seed)
    index.merge_waiting()
    fill(api, chunks, third, seed=9)  # not in the compact index at all
    agree(api, chunks, full_text, [first])
    agree(api, chunks, full_text, [second, third], scores=False)
    agree(api, chunks, full_text, [first, second, third], scores=False)
    agree(api, chunks, full_text, [third], scores=False)
    ProjectModel.create_instance(chunks.db_client).delete_project(first)
    assert {row[0] for row in rows(api, "SELECT project_id FROM keyword_postings")} == {second}
    agree(api, chunks, full_text, [second])


def test_deleted_and_unindexed_documents(api, index, chunks, full_text):
    pid = api.create_project("one")["project_id"]
    documents = sorted(fill(api, chunks, pid, documents=40))
    index.merge_waiting()
    rows(api, "DELETE FROM documents WHERE document_id = ANY(:d)", d=documents[:20])
    rows(api, "UPDATE documents SET status = 'processing' WHERE document_id = ANY(:d)",
         d=documents[20:25])
    agree(api, chunks, full_text, [pid], scores=False)
    agree(api, chunks, full_text, [pid], scores=False, match="all")
    assert index.clean() == 1
    assert rows(api, "SELECT sum(chunk_count) FROM keyword_segments")[0][0] == \
        api.chunk_count(pid)
    rows(api, "UPDATE documents SET status = 'indexed'")
    agree(api, chunks, full_text, [pid])
    assert index.clean() == 0
    rows(api, "DELETE FROM documents")
    index.clean()
    assert rows(api, "SELECT (SELECT count(*) FROM keyword_segments) + "
                "(SELECT count(*) FROM keyword_postings)")[0][0] == 0


def test_chunks_replaced(api, index, chunks, full_text):
    pid = api.create_project("one")["project_id"]
    first, second = sorted(fill(api, chunks, pid, documents=2))
    index.merge_waiting()
    chunks.delete_chunks_by_document(first)
    chunks.insert_many_chunks(pid, first, [{"chunk_index": 0, "chunk_text": "zebra alpha"}])
    # Added without deleting the others: those must not be merged twice.
    chunks.insert_many_chunks(pid, second, [{"chunk_index": 99, "chunk_text": "zebra beta"}])
    rows(api, "UPDATE documents SET chunk_count = "
         "(SELECT count(*) FROM chunks c WHERE c.document_id = documents.document_id)")
    assert merged_documents(api) == set()
    for _ in range(2):
        found, _ = chunks.keyword_search([pid], "zebra", "arabic_english", 10)
        assert len(found) == 2
        agree(api, chunks, full_text, [pid], scores=False)
        index.merge_waiting()
    assert merged_documents(api) == {first, second}
    postings = rows(api, "SELECT chunk_count, length(data) / 4 FROM keyword_postings")
    assert all(count == packed for count, packed in postings)
    index.clean()
    agree(api, chunks, full_text, [pid])


def test_uploads_and_processing_again(api, index):
    pid = api.create_project("one")["project_id"]
    document = api.upload(pid, raw=[("a.md", b"The turbine manual.\n")])["results"][0]["document"]
    api.upload(pid, raw=[("b.md", b"The travel budget.\n")])
    index.merge_waiting()

    def names(query):
        return [r["file_name"] for r in
                api.retrieve(pid, query=query, mode="keyword", top_k=5)["results"]]

    assert (names("turbine"), names("budget")) == (["a.md"], ["b.md"])
    # A new version replaces the merged one.
    api.upload(pid, raw=[("a.md", b"The compressor manual.\n")])
    assert (names("turbine"), names("compressor"), names("manual")) == ([], ["a.md"], ["a.md"])
    index.merge_waiting()
    assert (names("turbine"), names("compressor"), names("manual")) == ([], ["a.md"], ["a.md"])
    api.reindex(pid)
    assert names("compressor") == ["a.md"]
    assert document["document_id"] not in merged_documents(api)


def test_language_change_starts_again(api, index, chunks, full_text):
    pid = api.create_project("one", text_search_language="english")["project_id"]
    add_document(api, chunks, pid, "a.md", ["running engines"])
    index.merge_waiting()
    assert chunks.keyword_search([pid], "run", "english", 5)[0]
    ProjectModel.create_instance(chunks.db_client).update_project(
        pid, text_search_language="simple")
    assert merged_documents(api) == set()
    assert rows(api, "SELECT count(*) FROM keyword_postings")[0][0] == 0
    for _ in range(2):
        assert not chunks.keyword_search([pid], "run", "simple", 5)[0]
        assert chunks.keyword_search([pid], "running", "simple", 5)[0]
        index.merge_waiting()


def test_segments(api, index, chunks, full_text):
    """Chunk ids in several segments, and up to a segment's last."""
    pid = api.create_project("one")["project_id"]
    rows(api, f"SELECT setval('chunks_chunk_id_seq', {SEGMENT_SIZE - 40})")
    fill(api, chunks, pid, documents=30)
    index.merge_waiting()
    assert [row[0] for row in rows(
        api, "SELECT segment FROM keyword_segments ORDER BY segment")] == [0, 1]
    agree(api, chunks, full_text, [pid])
    agree(api, chunks, full_text, [pid], scores=False, match="all")


def test_waits_for_enough_chunks(api, chunks):
    pid = api.create_project("one")["project_id"]
    fill(api, chunks, pid, documents=3)
    count = api.chunk_count(pid)
    assert api.worker(KEYWORD_INDEX_MERGE_CHUNKS=count + 1).keyword_index.merge_waiting() == 0
    assert api.worker(KEYWORD_INDEX_MERGE_CHUNKS=0).keyword_index.merge_waiting() == 0
    assert api.worker(KEYWORD_INDEX_MERGE_CHUNKS=count).keyword_index.merge_waiting() == count


def test_a_document_changing_during_the_merge_stays_waiting(api, index, chunks, full_text,
                                                            monkeypatch):
    pid = api.create_project("one")["project_id"]
    changed, kept = sorted(fill(api, chunks, pid, documents=2))
    add = KeywordIndexModel._add

    def add_meanwhile(self, session, project_id, rows):
        add(self, session, project_id, rows)
        chunks.insert_many_chunks(pid, changed, [{"chunk_index": 99, "chunk_text": "zebra"}])

    monkeypatch.setattr(KeywordIndexModel, "_add", add_meanwhile)
    index.merge_batch(pid)
    monkeypatch.undo()
    assert merged_documents(api) == {kept}
    assert len(chunks.keyword_search([pid], "zebra", "arabic_english", 5)[0]) == 1
    agree(api, chunks, full_text, [pid], scores=False)


def test_searching_and_adding_while_merging(api, index, chunks, full_text):
    """Every indexed document is found, once, by every search meanwhile."""
    pid = api.create_project("one")["project_id"]
    ids = [add_document(api, chunks, pid, f"{i}.md", ["alpha common"])[1][0] for i in range(20)]
    done, errors = threading.Event(), []

    def run(work):
        def loop():
            try:
                while not done.is_set():
                    work()
            except Exception as error:
                errors.append(error)
        thread = threading.Thread(target=loop)
        thread.start()
        return thread

    def search():
        known = set(ids)
        found = [i for i, _ in chunks.keyword_search([pid], "common", "arabic_english", 1000)[0]]
        assert len(found) == len(set(found)) and known <= set(found)

    threads = [run(lambda: index.merge_waiting()), run(lambda: index.merge_waiting()),
               run(search), run(search)]
    for i in range(20, 80):
        ids.append(add_document(api, chunks, pid, f"{i}.md", ["alpha common"])[1][0])
    done.set()
    for thread in threads:
        thread.join(30)
    assert not errors, errors
    index.merge_waiting()
    assert len(merged_documents(api)) == 80
    agree(api, chunks, full_text, [pid], ("common", "alpha"))
