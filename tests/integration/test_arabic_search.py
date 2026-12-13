"""Arabic keyword search end to end: spellings that differ only in harakat,
hamza, ى/ي, ة/ه, Persian letters or tatweel find each other, and the default
language (arabic_english) stems Arabic and English words in one document."""
import os
from pathlib import Path

from sqlalchemy import text

SRC = Path(__file__).resolve().parents[2] / "src"
TEST_DATABASE_ENV = "PAGELORE_TEST_DATABASE_URL"

V1 = "/api/v1"
# Vocalized, with hamza forms, ى and ة, and tatweel.
ARABIC = ("# مدارس القاهرة\n\n"
          "تقع المَدْرَسَةُ الكبيرة قرب المستشفى في وسط القاهرة، ويـــدرس فيها أحمد مع إسلام. "
          "يذهب الطلاب إلى المكتبة كل صباح، ثم يعودون إلى الفصول لدراسة القرآن والرياضيات. "
          "وفي المساء تفتح المدرسة أبوابها للأهالي لحضور الأنشطة الثقافية والرياضية.\n")
ENGLISH = ("# Cairo schools\n\nThe large school stands near the hospital in central Cairo. "
           "Students go to the library every morning, then return to their classes. ") * 2
# Arabic and English in one document, as technical Arabic text often is.
MIXED = ("# نظام الحجز\n\nيستخدم نظام الحجز نماذج machine learning لتقديم التوصيات، "
         "ويعرض الفنادق القريبة من المستشفى. The booking engine ranks hotels by "
         "their reviews and the café ratings of each neighbourhood.\n")


def project(api, name, **body):
    return api.create_project(name, **body)


def add(api, project_id, name, content):
    result = api.upload(project_id, raw=[(name, content.encode("utf-8"))])["results"][0]
    assert result["status"] == "indexed", result
    return result["document"]


def keyword(api, project_id, query, **options):
    found = api.retrieve(project_id, query=query, mode="keyword", top_k=5, **options)
    return [r["file_name"] for r in found["results"]]


def get_project(api, project_id):
    response = api.client.get(f"{V1}/projects/{project_id}")
    assert response.status_code == 200, response.text
    return response.json()


def test_spellings_match_without_arabic_stemming(api):
    pid = project(api, "english", text_search_language="english")["project_id"]
    add(api, pid, "cairo.md", ARABIC)
    # As people type them: no harakat or hamza, ي for ى, ه for ة.
    for query in ("المدرسه", "المستشفي", "احمد", "اسلام", "القران", "ويدرس", "المَدرسةُ",
                  "المكتبه", "للاهالي"):
        assert keyword(api, pid, query) == ["cairo.md"], query
    assert keyword(api, pid, "المدرسه المستشفي", keyword_match="all") == ["cairo.md"]
    # Without Arabic stemming, ال stays part of the word: the Arabic
    # configurations (arabic_english, the default) remove it.
    assert keyword(api, pid, "مستشفي") == []
    assert keyword(api, pid, "المطار") == []
    assert keyword(api, pid, "المدرسه -المستشفي", keyword_match="all") == []


def test_arabic_stemming_with_the_spellings(api):
    pid = project(api, "arabic", text_search_language="arabic")["project_id"]
    add(api, pid, "cairo.md", ARABIC)
    for query in ("مدرسة", "مدرسه", "المدرسة", "المدرسه", "مستشفي", "المستشفي", "احمد",
                  "القران", "مكتبة", "المكتبه", "الأنشطة", "انشطه", "القاهره", "مَدْرَسَةٌ"):
        assert keyword(api, pid, query) == ["cairo.md"], query
    assert keyword(api, pid, "المطار") == []


def test_new_projects_stem_arabic_and_english_words(api):
    created = project(api, "default")
    assert created["text_search_language"] == "arabic_english"
    pid = created["project_id"]
    add(api, pid, "booking.md", MIXED)
    add(api, pid, "cairo.md", ARABIC)
    add(api, pid, "cairo-en.md", ENGLISH)
    # The Arabic words of the mixed document, stemmed and normalized.
    # (Postgres' Arabic stemmer doesn't join broken plurals: فندق, فنادق.)
    for query in ("الحجز", "حجز", "التوصية", "توصية", "القريبه", "الفنادق"):
        assert keyword(api, pid, query) == ["booking.md"], query
    # Its English words, stemmed as english does.
    for query in ("learning", "learn", "booked", "ranking", "review"):
        assert keyword(api, pid, query) == ["booking.md"], query
    # A query in both languages; every word must match with match=all.
    assert keyword(api, pid, "حجز booking reviews", keyword_match="all") == ["booking.md"]
    assert keyword(api, pid, "حجز libraries", keyword_match="all") == []
    assert keyword(api, pid, "مكتبة") == ["cairo.md"]
    assert keyword(api, pid, "student libraries") == ["cairo-en.md"]
    assert keyword(api, pid, "the") == []  # an English stop word
    assert keyword(api, pid, "ما هي التي في") == []  # Arabic ones
    # An Arabic question about the English document: its Arabic function
    # words don't pull the Arabic documents in.
    assert keyword(api, pid, "ما هي library التي يزورها students في morning؟") == \
        ["cairo-en.md"]


def test_accents_and_persian_letters(api):
    pid = project(api, "accents")["project_id"]
    add(api, pid, "booking.md", MIXED)
    add(api, pid, "persian.md", "# کتاب\n\nهذا الکتاب عن تاریخ المدارس في القاهرة.\n")
    # Accented Latin words are English words too: café, cafes, cafe.
    for query in ("cafe", "café", "cafes", "neighbourhoods"):
        assert keyword(api, pid, query) == ["booking.md"], query
    # Persian ک and ی are read as ك and ي, both ways.
    for query in ("الكتاب", "كتاب", "تاريخ", "تاریخ"):
        assert keyword(api, pid, query) == ["persian.md"], query


def test_the_default_language_is_a_setting(api, monkeypatch):
    monkeypatch.setenv("TEXT_SEARCH_LANGUAGE", "english")
    created = project(api, "english-default")
    assert created["text_search_language"] == "english"
    add(api, created["project_id"], "cairo.md", ARABIC)
    assert keyword(api, created["project_id"], "المستشفي") == ["cairo.md"]  # normalized


def test_arabic_english_stems_both(api):
    pid = project(api, "mixed", text_search_language="arabic_english")["project_id"]
    add(api, pid, "cairo.md", ARABIC)
    add(api, pid, "cairo-en.md", ENGLISH)
    assert keyword(api, pid, "مدرسة") == ["cairo.md"]
    assert keyword(api, pid, "student libraries") == ["cairo-en.md"]
    # Postgres' arabic keeps English words as they are.
    response = api.client.patch(f"{V1}/projects/{pid}", json={"text_search_language": "arabic"})
    assert response.status_code == 200, response.text
    assert keyword(api, pid, "student libraries") == []
    assert keyword(api, pid, "مدرسة") == ["cairo.md"]


def test_changing_the_language_keeps_the_normalization(api):
    pid = project(api, "switch", text_search_language="english")["project_id"]
    add(api, pid, "cairo.md", ARABIC)
    for language in ("arabic", "arabic_english", "simple", "english"):
        response = api.client.patch(f"{V1}/projects/{pid}",
                                    json={"text_search_language": language})
        assert response.status_code == 200, response.text
        assert keyword(api, pid, "المستشفي") == ["cairo.md"], language
        assert keyword(api, pid, "احمد") == ["cairo.md"], language


def vectors(api):
    with api.env.engine.connect() as connection:
        return dict(connection.execute(
            text("SELECT chunk_id, search_vector::text FROM chunks ORDER BY chunk_id")).all())


def test_the_migration_normalizes_existing_chunks(api):
    """Chunks indexed before the migration (without normalization) are
    rebuilt as new chunks are indexed now."""
    from alembic import command
    from alembic.config import Config

    accented = "# Cafés\n\nThe café serves crème brûlée and résumés are welcome.\n"
    changed = set()

    def new_chunks(name, content):
        known = set(vectors(api))
        add(api, pid, name, content)
        return set(vectors(api)) - known

    for language in ("english", "arabic", "arabic_english"):
        pid = project(api, f"old-{language}", text_search_language=language)["project_id"]
        changed |= new_chunks("cairo.md", ARABIC)
        if language == "arabic_english":
            continue  # a downgrade turns it into arabic: English words change
        new_chunks("cairo-en.md", ENGLISH)  # unchanged
        accented_chunks = new_chunks("cafe.md", accented)
        if language == "arabic":
            changed |= accented_chunks
    current = vectors(api)

    migrations = SRC / "models" / "db_schemes" / "pagelore"
    config = Config()
    config.set_main_option("script_location", str(migrations / "alembic"))
    config.set_main_option("prepend_sys_path", str(migrations))
    config.set_main_option("path_separator", "os")
    config.set_main_option("sqlalchemy.url",
                           os.environ[TEST_DATABASE_ENV].replace("%", "%%"))
    command.downgrade(config, "d5e8b3a17f40")
    try:
        before = vectors(api)
        # Only the chunks the normalization changes were indexed differently.
        assert {k for k in current if before[k] != current[k]} == changed
    finally:
        command.upgrade(config, "head")
    assert vectors(api) == current
