"""What the keyword index does to text before Postgres indexes it.

Arabic is written many ways for the same word: with or without harakat
(short vowel marks) and tatweel (the stretching ـ), with أ/إ/آ or a bare ا,
ى or ي at the end, ة or ه, and Persian ی/ک for ي/ك. Users type the plain forms.
So documents and queries are both normalized the same way before
``to_tsvector``:

* harakat, the superscript alef and tatweel are removed;
* أ إ آ ٱ become ا, ى and ی become ي, and ک becomes ك;
* Arabic punctuation (، ؛ ؟ ٪ ۔) and « » become their ASCII forms;
* ة becomes ه, except with the Arabic configurations (``arabic``,
  ``arabic_english``): their stemmer removes ة, but not a ه typed for it after
  ال, and changing ة to ه first stops it from stemming words with ال
  (المدرسة would no longer match مدرسة). So there a word-final ه becomes ة
  instead: المدرسه is then stemmed as المدرسة. The stemmer removes a
  pronoun ه and a ة alike (كتابه, كتابة -> كتاب), so most words keep
  matching; a few whose root ends in ه, written with ال (الفقه, الوجه), no
  longer match the form without it.
* with the Arabic configurations, common Arabic function words (في, من,
  التي, كيف, ...) are removed, as stop words: Postgres' ``arabic`` has none,
  and in a project that is mostly English they are rare enough for BM25 to
  weigh them heavily, so an Arabic question about an English document ranks
  the Arabic documents first;
* with the Arabic configurations, accented Latin letters lose their accents
  (é -> e): Postgres sends only plain-ASCII words to the English stemmer of
  ``arabic_english``, so résumés would otherwise stay as it is. résumé and
  resume then match.

``arabic_english`` (the default) stems each word by its script: Arabic
words as ``arabic`` does, English words as ``english`` does. So it suits
Arabic, English and mixed documents alike.

Text without Arabic, « » or accented Latin letters is not changed.
"""
import re
import unicodedata
from typing import Tuple

from sqlalchemy import func

# Harakat (U+064B-U+065F), the superscript alef (U+0670) and tatweel (U+0640),
# as a Postgres regular expression.
ARABIC_MARKS = "[\u064B-\u065F\u0670\u0640]"
# أ إ آ ٱ ى ی ک -> ا ا ا ا ي ي ك, and Arabic punctuation (، ؛ ؟ ٪ ۔ « ») ->
# , ; ? % . " ": a database with the C locale reads any non-ASCII character
# as a letter, so «التوصيات،» would be indexed with its comma.
LETTERS_FROM = ("\u0623\u0625\u0622\u0671\u0649\u06CC\u06A9"
                "\u060C\u061B\u061F\u066A\u06D4\u00AB\u00BB")
LETTERS_TO = "\u0627\u0627\u0627\u0627\u064A\u064A\u0643,;?%.\"\""
# ة -> ه, for configurations that don't stem Arabic.
TA_MARBUTA, HA = "\u0629", "\u0647"
# A word-final ه (followed by a non-letter or the end), for Arabic
# configurations: becomes ة.
FINAL_HA = "\u0647([^\u0621-\u064A]|$)"
# Configurations whose stemmer handles ة itself. ``arabic_english`` (made by
# a migration) is ``arabic`` with English words stemmed as ``english`` does:
# Postgres' ``arabic`` leaves them, and their stop words, as they are.
ARABIC_CONFIGS = frozenset({"arabic", "arabic_english"})


def latin_folding() -> Tuple[str, str]:
    """Accented Latin letters (U+00C0-U+024F) and their plain ASCII letter."""
    letters, plain = [], []
    for code in range(0xC0, 0x250):
        letter = chr(code)
        base = unicodedata.normalize("NFD", letter)[0]
        if base != letter and base.isascii() and base.isalpha():
            letters.append(letter)
            plain.append(base)
    # No decomposition, but read as the plain letter.
    return "".join(letters) + "øØđĐłŁıħĦŧŦ", "".join(plain) + "oOdDlLihHtT"


LATIN_FROM, LATIN_TO = latin_folding()

# Arabic function words: prepositions, pronouns, demonstratives, relatives,
# question words, particles, and the common forms with و/ف or a pronoun.
ARABIC_STOP_WORDS_TEXT = """
في من الى إلى على عن مع بين حتى منذ خلال عند لدى حول دون قبل بعد عبر نحو ضد
هو هي هم هن هما انا أنا انت أنت انتم أنتم نحن
هذا هذه ذلك تلك هؤلاء اولئك أولئك هنا هناك
الذي التي الذين اللذان اللتان اللذين اللتين اللاتي اللواتي
ما ماذا كيف متى اين أين لماذا هل كم اي أي
و ف ثم او أو بل لكن لا لم لن ليس ليست قد لقد ان أن إن انه أنه إنه انها أنها إنها
كان كانت كانوا يكون تكون كل بعض غير اذا إذا لو كما مثل ايضا أيضا فقط حيث عندما بينما
تم يتم
له لها لهم فيه فيها فيهم منه منها منهم عليه عليها عليهم عنه عنها به بها بهم اليه إليه اليها إليها
وفي ومن والى وإلى وعلى وعن ومع وهو وهي وهم وهذا وهذه وذلك والتي والذي والذين وما وكيف
وكان وكانت ولا ولم ولن وقد وان وأن وإن وكل وبين فان فإن فقد فلا
"""


def letter_folding(language: str) -> Tuple[str, str]:
    """The ``translate`` arguments for ``language``: letters, replacements."""
    if language in ARABIC_CONFIGS:
        return LETTERS_FROM + LATIN_FROM, LETTERS_TO + LATIN_TO
    return LETTERS_FROM + TA_MARBUTA, LETTERS_TO + HA


def _fold_arabic_word(word: str) -> str:
    word = word.translate(str.maketrans(LETTERS_FROM, LETTERS_TO))
    return re.sub(FINAL_HA, TA_MARBUTA + "\\1", word)


# As they read after the letter folding (هذه -> هذة), longest first.
ARABIC_STOP_WORDS = sorted({_fold_arabic_word(w) for w in ARABIC_STOP_WORDS_TEXT.split()},
                           key=lambda w: (-len(w), w))
# One of them as a whole word (the letter before it, if any, is kept).
ARABIC_STOP_WORD = ("([^\u0621-\u064A]|^)(" + "|".join(ARABIC_STOP_WORDS)
                    + ")(?=[^\u0621-\u064A]|$)")


def normalized(expression, language: str):
    """SQL: ``expression`` (text) as the keyword index sees it."""
    letters_from, letters_to = letter_folding(language)
    expression = func.translate(func.regexp_replace(expression, ARABIC_MARKS, "", "g"),
                                letters_from, letters_to)
    if language in ARABIC_CONFIGS:
        expression = func.regexp_replace(expression, FINAL_HA, TA_MARBUTA + "\\1", "g")
        expression = func.regexp_replace(expression, ARABIC_STOP_WORD, "\\1", "g")
    return expression


def normalized_sql(expression: str, language: str, prefix: str = "norm") -> Tuple[str, dict]:
    """The same as SQL text: ``expression`` normalized, and the parameters
    it uses (named ``<prefix>_...``)."""
    letters_from, letters_to = letter_folding(language)
    sql = (f"translate(regexp_replace({expression}, :{prefix}_marks, '', 'g'), "
           f":{prefix}_from, :{prefix}_to)")
    params = {f"{prefix}_marks": ARABIC_MARKS, f"{prefix}_from": letters_from,
              f"{prefix}_to": letters_to}
    if language in ARABIC_CONFIGS:
        sql = (f"regexp_replace(regexp_replace({sql}, :{prefix}_ha, :{prefix}_ta, 'g'), "
               f":{prefix}_stop, :{prefix}_keep, 'g')")
        params.update({f"{prefix}_ha": FINAL_HA, f"{prefix}_ta": TA_MARBUTA + "\\1",
                       f"{prefix}_stop": ARABIC_STOP_WORD, f"{prefix}_keep": "\\1"})
    return sql, params


def normalize(text: str, language: str) -> str:
    """The same in Python (for tests and checks)."""
    text = re.sub(ARABIC_MARKS, "", text)
    letters_from, letters_to = letter_folding(language)
    text = text.translate(str.maketrans(letters_from, letters_to))
    if language in ARABIC_CONFIGS:
        text = re.sub(FINAL_HA, TA_MARBUTA + "\\1", text)
        text = re.sub(ARABIC_STOP_WORD, "\\1", text)
    return text
