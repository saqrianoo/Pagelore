"""Where the default recursive splitter cuts text."""
from stores.chunking.ChunkerFactory import ChunkerFactory
from stores.chunking.ChunkerInterface import ChunkingConfig
from stores.loaders.LoaderInterface import LoadedDocument, Section

# A long paragraph hard-wrapped at about 60 characters, as PDF text is, with
# a word hyphenated across a line break.
WRAPPED = """Pagelore turns documents into chunks that keep their location in
the source file. Each chunk is embedded and stored in the vector
database, and its text is kept in Postgres for keyword search. The
retrieval layer combines vector search with BM25 and can rerank the
best candidates with a cross-encoder before returning them. Results
carry citations with pages, sections and timestamps, so an app can
show where every passage came from. Projects keep their own collec-
tion and chunking settings, and documents can be re-sent to make new
versions that replace the old ones completely."""


def chunk(text, **options):
    loaded = LoadedDocument(sections=[Section(text=text)], loader="test", content_type="text")
    config = ChunkingConfig.from_settings(strategy="recursive", **options)
    return ChunkerFactory().chunk(loaded, config)


def test_hard_wrapped_text_is_cut_at_sentence_ends():
    chunks = chunk(WRAPPED, chunk_size=200, chunk_overlap=0)
    assert len(chunks) > 2
    for piece in chunks:
        assert piece.text[0].isupper(), piece.text  # starts a sentence
        assert piece.text.endswith("."), piece.text  # ends one
        assert not piece.text.endswith("-")


def test_overlap_starts_at_a_sentence():
    # The overlap is whole sentences (the longest here is about 140 chars).
    chunks = chunk(WRAPPED, chunk_size=300, chunk_overlap=150)
    assert len(chunks) > 2
    for previous, piece in zip(chunks, chunks[1:]):
        assert piece.text[0].isupper(), piece.text
        assert piece.char_start < previous.char_end  # the overlap is there


def test_lines_without_sentence_ends_are_still_cut_at_lines():
    listing = "\n".join(f"item {i:02d} of the inventory list" for i in range(30))
    chunks = chunk(listing, chunk_size=150, chunk_overlap=0)
    assert len(chunks) > 1
    assert all(piece.text.startswith("item ") for piece in chunks)
    assert all(piece.text.endswith("inventory list") for piece in chunks)


def test_hard_split_only_keeps_the_overlap():
    text = "abcdefghij" * 50  # 500 characters, no separator anywhere
    chunks = chunk(text, chunk_size=100, chunk_overlap=20, separators=[""])
    assert [c.char_start for c in chunks] == [0, 80, 160, 240, 320, 400]
    assert all(len(c.text) == 100 for c in chunks[:-1])


def test_a_blank_form_separator_means_the_defaults():
    from routes.data import chunking_form

    assert chunking_form(separators=[""]).separators is None
    assert chunking_form(separators=["", ""]).separators is None
    assert chunking_form(separators=["\n", ""]).separators == ["\n", ""]


def sentences(text):
    import re
    from stores.chunking.splitting import SENTENCE_PATTERN
    return [s for s in re.split(SENTENCE_PATTERN, text) if s]


def test_titles_and_abbreviations_do_not_end_a_sentence():
    assert sentences("Dr. Amina Farouk met Mr. Adel Samir, e.g. at the museum. "
                     "They left in 1922. Prof. Hassan stayed!") == [
        "Dr. Amina Farouk met Mr. Adel Samir, e.g. at the museum.",
        "They left in 1922.", "Prof. Hassan stayed!"]
    assert sentences("تقول د. أمينة فاروق إن المدينة قديمة. وقال أ. محمد إنها جميلة.") == [
        "تقول د. أمينة فاروق إن المدينة قديمة.", "وقال أ. محمد إنها جميلة."]


def test_a_list_number_stays_with_its_item():
    text = "Steps:\n1. Book the tickets online. Then pay.\n  12. Carry water.\nThere were 5. Then 6."
    assert sentences(text) == ["Steps:\n1. Book the tickets online.", "Then pay.",
                               "12. Carry water.", "There were 5.", "Then 6."]
    assert sentences("1. Book the tickets.") == ["1. Book the tickets."]


def test_the_sentence_strategy_keeps_names_whole():
    loaded = LoadedDocument(sections=[Section(text=(
        "In Cairo we met Mr. Adel Samir at the museum. He showed us the old city.\n"
        "1. Book the tickets online before you go."))], loader="test", content_type="text")
    config = ChunkingConfig.from_settings(strategy="sentence", chunk_size=60, chunk_overlap=0)
    texts = [c.text for c in ChunkerFactory().chunk(loaded, config)]
    assert not any(t.endswith(("Mr.", "1.")) for t in texts), texts
    assert any(t.startswith("1. Book") for t in texts), texts


def test_arabic_meem_is_a_title_after_a_word_and_ends_a_year():
    assert sentences("وقد زارها م. عادل سمير. ثم عاد.") == ["وقد زارها م. عادل سمير.", "ثم عاد."]
    assert sentences("بُني عام 1990 م. ثم هُدم.") == ["بُني عام 1990 م.", "ثم هُدم."]
    assert sentences("بُني عام ١٩٩٠ م. ثم هُدم.") == ["بُني عام ١٩٩٠ م.", "ثم هُدم."]
