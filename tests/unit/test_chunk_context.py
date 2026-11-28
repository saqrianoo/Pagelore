"""Contextual chunks: the document excerpt, reply cleaning, the writer (with
a fake LLM) and the llm_context option check."""
from types import SimpleNamespace

import pytest

from fakes import make_fake_llm
from stores.chunking.ChunkerFactory import contextual_text
from stores.chunking.ChunkerInterface import Chunk, ChunkingConfig
from stores.llm.chunk_context import (HEAD_CHARS, OMITTED, ChunkContextWriter, clean_context,
                                      document_excerpt)
from stores.llm.LLMInterface import LLMError
from utils.config import Settings


def numbered_text(length):
    """Text whose every 10-character block is unique (to locate excerpts)."""
    return "".join(f"{i:09d} " for i in range(length // 10 + 1))[:length]


def test_short_document_is_sent_whole():
    text = "a" * 1000
    assert document_excerpt(text, 100, 200, 5000) == text


@pytest.mark.parametrize("start", [0, 1500, 30_000, 77_000, 99_500])
def test_long_document_excerpt_holds_the_head_and_the_chunk(start):
    text = numbered_text(100_000)
    end = min(start + 400, len(text))
    excerpt = document_excerpt(text, start, end, 20_000)
    assert len(excerpt) <= 20_000
    assert text[start:end] in excerpt
    assert excerpt.startswith(text[:min(HEAD_CHARS, 2000)])
    if start > 10_000:
        assert OMITTED in excerpt
    if end < 90_000:
        assert excerpt.endswith(OMITTED.rstrip())


def test_neighboring_chunks_share_an_excerpt():
    text = numbered_text(100_000)
    excerpts = {document_excerpt(text, s, s + 500, 20_000) for s in range(41_000, 44_000, 500)}
    assert len(excerpts) == 1


def test_chunk_across_a_window_end_is_still_inside():
    text = numbered_text(100_000)
    for start in range(0, 99_000, 997):
        excerpt = document_excerpt(text, start, start + 900, 20_000)
        assert text[start:start + 900] in excerpt, start


def test_clean_context():
    assert clean_context("  Context:\n This is  about\nQ3. ") == "This is about Q3."
    assert clean_context(None) == ""
    long = clean_context("word " * 400, max_chars=100)
    assert long.endswith("...") and len(long) <= 103 and "wor..." not in long


def test_writer_reuses_dedupes_and_keeps_order():
    llm = make_fake_llm(["Context one.", "Context two."])
    writer = ChunkContextWriter(llm, concurrency=1)
    document = "alpha beta gamma alpha"
    chunks = [("alpha", 0, 5), ("beta", 6, 10), ("gamma", 11, 16), ("alpha", 17, 22)]
    result = writer.write(document, 'a "quoted".txt', chunks, known={"gamma": "Known."})
    assert result.contexts == ["Context one.", "Context two.", "Known.", "Context one."]
    assert (result.generated, result.reused) == (2, 1)
    assert (result.input_tokens, result.output_tokens) == (20, 10)
    assert len(llm.requests) == 2 and all(r.cache_system for r in llm.requests)
    request = llm.requests[0]
    assert '<document name="a \'quoted\'.txt">' in request.system and document in request.system
    assert "<chunk>\nalpha\n</chunk>" in request.messages[-1].content
    assert "[...]" not in request.system


def test_writer_marks_an_excerpt():
    llm = make_fake_llm(["C."])
    text = numbered_text(50_000)
    ChunkContextWriter(llm, max_document_chars=10_000).write(text, "f", [(text[30_000:30_100],
                                                                         30_000, 30_100)])
    assert "only its start and the part around the chunk" in llm.requests[0].system


def test_writer_without_offsets_and_nothing_to_do():
    llm = make_fake_llm(["C."])
    writer = ChunkContextWriter(llm)
    assert writer.write("text", "f", [("text", None, None)]).contexts == ["C."]
    result = writer.write("text", "f", [("text", None, None)], known={"text": "K."})
    assert result.contexts == ["K."] and result.generated == 0 and len(llm.requests) == 1


def test_writer_failure_raises():
    llm = make_fake_llm(["ok", LLMError("boom")])
    writer = ChunkContextWriter(llm, concurrency=2)
    chunks = [(f"chunk {i}", i * 10, i * 10 + 7) for i in range(6)]
    with pytest.raises(LLMError, match="boom"):
        writer.write("x" * 100, "f", chunks)


def test_contextual_text_puts_the_context_before_the_chunk():
    chunk = Chunk(text="Revenue grew 4%.", char_start=0, char_end=16, metadata={})
    text = contextual_text(chunk, "report.pdf", context="From ACME's 2024 report, Q3.")
    assert text.endswith("</document_metadata>\n\nFrom ACME's 2024 report, Q3.\n\n"
                         "Revenue grew 4%.")
    assert contextual_text(chunk, "report.pdf").endswith("\n\nRevenue grew 4%.")


def process_controller(llm_client=None, **settings):
    from controllers.ProcessController import ProcessController

    controller = ProcessController.__new__(ProcessController)
    controller.settings = Settings.model_construct(**settings)
    controller.llm_client = llm_client
    return controller


def test_llm_context_setting_and_option():
    assert ChunkingConfig.from_settings(Settings.model_construct(CHUNK_LLM_CONTEXT=True)) \
        .llm_context is True
    assert ChunkingConfig.from_settings(None, llm_context=True).llm_context is True


def test_llm_context_needs_an_llm_except_for_previews():
    from stores.chunking.splitting import ChunkingError

    controller = process_controller()
    with pytest.raises(ChunkingError, match="LLM_PROVIDER"):
        controller.chunking_config(None, {"llm_context": True})
    assert controller.chunking_config(None, {"llm_context": True}, preview=True).llm_context
    assert controller.chunking_config(None, {"llm_context": False}).llm_context is False
    project = SimpleNamespace(chunking={"llm_context": True})
    with pytest.raises(ChunkingError):
        controller.chunking_config(project, None)
    assert process_controller(make_fake_llm()).chunking_config(project, None).llm_context
