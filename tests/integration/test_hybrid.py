"""Keyword (Postgres full-text, BM25) and hybrid retrieval."""
import pytest

DOCS = {
    "zebra.txt": "Zebra herds cross the data plains. Data about data is metadata.",
    "data.txt": "Data pipelines move data. Data warehouses store data. Data everywhere.",
    "running.txt": "The runners were running quickly through the databases of the city.",
    "apple.txt": "Apple pie with cinnamon is a classic dessert.",
    "banana.txt": "Apple and banana smoothie for breakfast.",
    "code.txt": "Error code XK-2041 means the license server can not be reached.",
}


@pytest.fixture
def words(api):
    project = api.create_project("words")
    pid = project["project_id"]
    project["ids"] = {name: api.upload_one(pid, raw=(name, text.encode()))["document_id"]
                      for name, text in DOCS.items()}
    return project


def files(response):
    return [r["file_name"] for r in response["results"]]


def test_chunks_get_a_search_vector(api, words):
    assert api.sql("select count(*) from chunks where search_vector is null") == 0
    assert api.sql("select count(*) from chunks") == len(DOCS)


def test_keyword_mode_finds_exact_words_and_stems(api, words):
    pid = words["project_id"]
    code = api.retrieve(pid, query="XK-2041", mode="keyword")
    assert files(code) == ["code.txt"] and code["mode"] == "keyword"
    assert code["results"][0]["score"] > 0 and "vector_score" not in code["results"][0]
    stats = code["stats"]
    assert stats["keyword_candidates"] == 1 and "vector_candidates" not in stats
    assert stats["keyword_terms"] == ["-2041", "xk"]  # Postgres reads "-2041" as a number

    stemmed = api.retrieve(pid, query="run database", mode="keyword")
    assert files(stemmed) == ["running.txt"]
    assert set(stemmed["stats"]["keyword_terms"]) == {"run", "databas"}


def test_bm25_prefers_rare_words(api, words):
    # "data" is in two documents, "zebra" in one: the zebra document wins
    # although data.txt repeats "data" far more often.
    response = api.retrieve(words["project_id"], query="data zebra", mode="keyword")
    assert files(response)[:2] == ["zebra.txt", "data.txt"]
    scores = [r["score"] for r in response["results"]]
    assert scores == sorted(scores, reverse=True)


def test_keyword_match_all_uses_web_search_syntax(api, words):
    pid = words["project_id"]
    assert set(files(api.retrieve(pid, query="apple", mode="keyword"))) == \
        {"apple.txt", "banana.txt"}
    assert files(api.retrieve(pid, query="apple -banana", mode="keyword",
                              keyword_match="all")) == ["apple.txt"]
    assert files(api.retrieve(pid, query="apple banana", mode="keyword",
                              keyword_match="all")) == ["banana.txt"]
    assert files(api.retrieve(pid, query='"banana smoothie"', mode="keyword",
                              keyword_match="all")) == ["banana.txt"]
    assert files(api.retrieve(pid, query='"smoothie banana"', mode="keyword",
                              keyword_match="all")) == []
    assert set(files(api.retrieve(pid, query="cinnamon or smoothie", mode="keyword",
                                  keyword_match="all"))) == {"apple.txt", "banana.txt"}


def test_stop_words_and_odd_characters(api, words):
    pid = words["project_id"]
    empty = api.retrieve(pid, query="the and of", mode="keyword")
    assert empty["results"] == [] and empty["stats"]["keyword_terms"] == []
    assert len(empty["warnings"]) == 1 and "stop words" in empty["warnings"][0]
    for query in ["O'Brien's \\ path", "a & b | !c", "(:*)", "'''"]:
        api.retrieve(pid, query=query, mode="keyword")
        api.retrieve(pid, query=query, mode="keyword", keyword_match="all")


def test_keyword_filters_run_in_sql(api, words):
    pid, ids = words["project_id"], words["ids"]
    only = api.retrieve(pid, query="apple", mode="keyword",
                        filters={"document_ids": [ids["banana.txt"]]})
    assert files(only) == ["banana.txt"] and only["stats"]["filtered"] == 0
    pdf = api.upload_one(pid, "paper.pdf", strategy="page")["document_id"]
    pages = api.retrieve(pid, query="page", mode="keyword", top_k=10,
                         filters={"page_from": 2, "page_to": 3})
    assert sorted(r["metadata"]["page_start"] for r in pages["results"]) == [2, 3]
    assert {r["document_id"] for r in pages["results"]} == {pdf}
    assert pages["stats"]["filtered"] == 0


def test_keyword_diversity_and_document_cap(api, words):
    pid = words["project_id"]
    plain = api.retrieve(pid, query="data apple", mode="keyword", top_k=3)
    diverse = api.retrieve(pid, query="data apple", mode="keyword", top_k=3, diversity=0.8)
    assert diverse["results"][0]["chunk_id"] == plain["results"][0]["chunk_id"]
    assert len(diverse["results"]) == 3 and diverse["warnings"] == []


def test_hybrid_fuses_both_lists(api, words):
    pid = words["project_id"]
    response = api.retrieve(pid, query="apple breakfast", mode="hybrid", top_k=10)
    assert response["mode"] == "hybrid"
    results = response["results"]
    scores = [r["score"] for r in results]
    assert scores == sorted(scores, reverse=True)
    stats = response["stats"]
    assert stats["candidates"] == stats["vector_candidates"] + stats["keyword_candidates"]
    assert results[0]["file_name"] == "banana.txt"
    top = results[0]
    assert top["vector_rank"] >= 1 and top["keyword_rank"] == 1
    assert top["score"] == pytest.approx(0.5 / (60 + top["vector_rank"]) + 0.5 / 61)
    # Chunks only the vector list found have no keyword fields.
    vector_only = [r for r in results if "keyword_rank" not in r]
    assert vector_only and all("vector_rank" in r for r in vector_only)


def test_hybrid_alpha_extremes_follow_one_list(api, words):
    pid = words["project_id"]
    query = "apple breakfast"
    vector = api.retrieve(pid, query=query, top_k=4)
    keyword = api.retrieve(pid, query=query, mode="keyword", top_k=4)
    assert [r["chunk_id"] for r in api.retrieve(pid, query=query, mode="hybrid", alpha=1,
                                                top_k=4)["results"]] == \
        [r["chunk_id"] for r in vector["results"]]
    only_keywords = api.retrieve(pid, query=query, mode="hybrid", alpha=0, top_k=4)
    assert [r["chunk_id"] for r in only_keywords["results"]][:len(keyword["results"])] == \
        [r["chunk_id"] for r in keyword["results"]]


def test_hybrid_relative_score(api, words):
    response = api.retrieve(words["project_id"], query="apple breakfast", mode="hybrid",
                            fusion="relative_score", top_k=10)
    results = response["results"]
    assert results[0]["file_name"] == "banana.txt"
    assert results[0]["score"] == pytest.approx(1.0)  # best in both lists
    assert all(0.0 <= r["score"] <= 1.0 for r in results)


def test_hybrid_with_a_query_vector(api, words):
    from fakes import hash_vector
    pid = words["project_id"]
    by_text = api.retrieve(pid, query="apple breakfast", mode="hybrid")
    by_vector = api.retrieve(pid, query="apple breakfast", mode="hybrid",
                             vector=hash_vector("apple breakfast"))
    assert [r["chunk_id"] for r in by_vector["results"]] == \
        [r["chunk_id"] for r in by_text["results"]]


def test_mode_validation(api, words):
    pid = words["project_id"]
    api.retrieve(pid, expect=422, mode="keyword")
    api.retrieve(pid, expect=422, mode="keyword", query="x", vector=[0.1])
    api.retrieve(pid, expect=422, mode="hybrid", vector=[0.1])
    api.retrieve(pid, expect=422, mode="semantic", query="x")
    api.retrieve(pid, expect=422, mode="hybrid", query="x", alpha=1.5)
    api.retrieve(pid, expect=422, mode="hybrid", query="x", fusion="max")


def test_keyword_mode_works_while_the_vector_index_is_not_usable(api, words, make_embedder):
    pid = words["project_id"]
    api.env.app.state.embedding_client = make_embedder("hash-v2")
    assert files(api.retrieve(pid, query="XK-2041", mode="keyword")) == ["code.txt"]
    api.retrieve(pid, expect=409, query="XK-2041", mode="hybrid")
    api.retrieve(pid, expect=409, query="XK-2041")


def test_project_language(api):
    # The default stems English words as english does.
    english = api.create_project("en")
    assert english["text_search_language"] == "arabic_english"
    simple = api.create_project("simple", text_search_language=" Simple ")
    assert simple["text_search_language"] == "simple"
    response = api.client.post("/api/v1/projects", json={"project_name": "bad",
                                                         "text_search_language": "klingon"})
    assert response.status_code == 422 and "klingon" in response.json()["detail"]

    for project in (english, simple):
        api.upload_one(project["project_id"], raw=("r.txt", DOCS["running.txt"].encode()))
    assert files(api.retrieve(english["project_id"], query="run", mode="keyword")) == ["r.txt"]
    assert files(api.retrieve(simple["project_id"], query="run", mode="keyword")) == []
    assert files(api.retrieve(simple["project_id"], query="running", mode="keyword")) == ["r.txt"]

    # Both projects together: each is searched with its own language.
    both = api.client.post("/api/v1/retrieve", json={
        "project_ids": [english["project_id"], simple["project_id"]], "query": "running",
        "mode": "keyword", "dedupe": False}).json()
    assert {r["project_id"] for r in both["results"]} == {english["project_id"],
                                                          simple["project_id"]}
    assert set(both["stats"]["keyword_terms"]) == {"run", "running"}

    # Changing the language rebuilds the project's keyword index.
    response = api.client.patch(f"/api/v1/projects/{simple['project_id']}",
                                json={"text_search_language": "english"})
    assert response.status_code == 200 and response.json()["text_search_language"] == "english"
    assert files(api.retrieve(simple["project_id"], query="run", mode="keyword")) == ["r.txt"]
    response = api.client.patch(f"/api/v1/projects/{simple['project_id']}",
                                json={"text_search_language": "nope"})
    assert response.status_code == 422


def test_text_search_languages_endpoint(api):
    response = api.client.get("/api/v1/data/text-search-languages")
    assert response.status_code == 200
    body = response.json()
    assert body["default"] == "arabic_english"
    assert {"simple", "english", "german", "arabic", "arabic_english"} <= set(body["languages"])


@pytest.mark.parametrize("lexeme", ["o'brien", "a\\b", "x|y", "it's\\'", "-2041", "&!:*()"])
def test_tsquery_quoting_round_trips(api, lexeme):
    from models.ChunkModel import tsquery_any
    assert api.sql("select array_to_tsvector(ARRAY[CAST(:l AS text)]) @@ CAST(:q AS tsquery)",
                   l=lexeme, q=tsquery_any([lexeme])) is True
    assert api.sql("select array_to_tsvector(ARRAY['other']) @@ CAST(:q AS tsquery)",
                   q=tsquery_any([lexeme])) is False
