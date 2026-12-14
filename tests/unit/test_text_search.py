"""Arabic normalization for the keyword index (no database)."""
import pytest

from models.text_search import LATIN_FROM, LATIN_TO, letter_folding, normalize


@pytest.mark.parametrize("text, plain", [
    ("مَدْرَسَةٌ", "مدرسه"),           # harakat
    ("مـــدرسة", "مدرسه"),             # tatweel
    ("أحمد إسلام آمن ٱلقرآن", "احمد اسلام امن القران"),  # hamza forms, wasla
    ("مستشفى على", "مستشفي علي"),      # alef maqsura
    ("قُرْآنٌ", "قران"),
    ("کتاب فارسی", "كتاب فارسي"),      # Persian kaf and yeh
    ("«نعم»، لا؛ لماذا؟ ٥٠٪ ۔", '"نعم", لا; لماذا? ٥٠% .'),  # punctuation
])
def test_normalize_for_other_configurations(text, plain):
    assert normalize(text, "english") == plain
    assert normalize(text, "simple") == plain


def test_the_arabic_configuration_keeps_ta_marbuta():
    # Its stemmer handles ة; changing it first breaks words with ال.
    assert normalize("المَدْرَسَةُ المستشفى", "arabic") == "المدرسة المستشفي"
    assert "ة" not in letter_folding("arabic")[0]
    assert "ة" not in letter_folding("arabic_english")[0]
    assert "ة" in letter_folding("english")[0]


def test_the_arabic_configurations_turn_a_final_ha_into_ta_marbuta():
    # So their stemmer treats a ه typed for ة, after ال, as ة.
    for language in ("arabic", "arabic_english"):
        assert normalize("الباحثه دراسه القاهره.", language) == "الباحثة دراسة القاهرة."
        assert normalize("هندسه الهندسة", language) == "هندسة الهندسة"  # only word-final
        assert normalize("فارسیه", language) == "فارسية"  # after the Persian yeh is folded
    assert normalize("الباحثه", "english") == "الباحثه"


def test_the_arabic_configurations_fold_latin_accents():
    # Postgres sends only plain-ASCII words to arabic_english's English stemmer.
    for language in ("arabic", "arabic_english"):
        assert normalize("Résumés, café, naïve, Ærø, Łódź, ŞİŞLİ", language) == \
            "Resumes, cafe, naive, Æro, Lodz, SISLI"
    assert normalize("résumé", "english") == "résumé"
    assert normalize("résumé", "french") == "résumé"


def test_the_arabic_configurations_drop_function_words():
    for language in ("arabic", "arabic_english"):
        assert normalize("في المدرسة التي في القاهرة", language).split() == ["المدرسة", "القاهرة"]
        assert normalize("ما هي أدوات Rahhal وكيف تعمل كل منها؟", language).split() == \
            ["ادوات", "Rahhal", "تعمل", "?"]
        assert normalize("Factory Pattern و MVC", language).split() == ["Factory", "Pattern", "MVC"]
        assert normalize("هذه فيه عليه", language).split() == []  # also as folded (هذة)
        # Only whole words: these hold one.
        assert normalize("فيلم منهج هوية وفيات كيفية", language) == "فيلم منهج هوية وفيات كيفية"
    # The other configurations keep them.
    assert normalize("في المدرسة التي", "english") == "في المدرسه التي"


def test_latin_folding_table():
    assert len(LATIN_FROM) == len(LATIN_TO) == len(set(LATIN_FROM))
    assert LATIN_TO.isascii() and LATIN_TO.isalpha()
    for letter, plain in [("é", "e"), ("Ç", "C"), ("ñ", "n"), ("ø", "o"), ("ı", "i"),
                          ("ș", "s"), ("ǰ", "j")]:
        assert LATIN_TO[LATIN_FROM.index(letter)] == plain
    # Letters that aren't one plain letter stay.
    for letter in "ßæœÆŒðþ":
        assert letter not in LATIN_FROM


def test_other_text_is_unchanged():
    text = "Schools in Cairo — 2026, ٢٠٢٦ (Arabic digits stay) ß"
    for language in ("english", "simple", "arabic", "arabic_english"):
        assert normalize(text, language) == text
