"""Normalize Arabic in the keyword index and add the arabic_english text
search configuration

Revision ID: a8f3c6e19d27
Revises: d5e8b3a17f40
Create Date: 2026-12-13 12:00:00.000000

"""
import re
import unicodedata
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a8f3c6e19d27'
down_revision: Union[str, Sequence[str], None] = 'd5e8b3a17f40'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# As models/text_search.py at this revision: harakat, the superscript alef
# and tatweel removed; أ إ آ ٱ -> ا, ى ی -> ي, ک -> ك, and ، ؛ ؟ ٪ ۔ « » ->
# , ; ? % . " "; then ة -> ه, except
# for the Arabic configurations, where accented Latin letters lose their
# accents, a word-final ه becomes ة (their stemmer handles ة) and Arabic
# function words are removed.
MARKS = "[\u064B-\u065F\u0670\u0640]"
LETTERS_FROM = ("\u0623\u0625\u0622\u0671\u0649\u06CC\u06A9"
                "\u060C\u061B\u061F\u066A\u06D4\u00AB\u00BB")
LETTERS_TO = "\u0627\u0627\u0627\u0627\u064A\u064A\u0643,;?%.\"\""
TA_MARBUTA, HA = "\u0629", "\u0647"
FINAL_HA = "\u0647([^\u0621-\u064A]|$)"
HAS_ARABIC = "[\u0600-\u06FF\u00AB\u00BB]"
HAS_ACCENTED_LATIN = "[\u00C0-\u024F]"
ARABIC_CONFIGS = "('arabic', 'arabic_english')"


def _latin_folding():
    letters, plain = [], []
    for code in range(0xC0, 0x250):
        letter = chr(code)
        base = unicodedata.normalize("NFD", letter)[0]
        if base != letter and base.isascii() and base.isalpha():
            letters.append(letter)
            plain.append(base)
    return "".join(letters) + "øØđĐłŁıħĦŧŦ", "".join(plain) + "oOdDlLihHtT"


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


def _stop_word_pattern() -> str:
    def fold(word):
        word = word.translate(str.maketrans(LETTERS_FROM, LETTERS_TO))
        return re.sub(FINAL_HA, TA_MARBUTA + "\\1", word)
    words = sorted({fold(w) for w in ARABIC_STOP_WORDS_TEXT.split()}, key=lambda w: (-len(w), w))
    return "([^\u0621-\u064A]|^)(" + "|".join(words) + ")(?=[^\u0621-\u064A]|$)"


def _rebuild(normalize: bool) -> None:
    """Rebuild the vectors of chunks the normalization changes: those with
    Arabic text or « », and, in the Arabic configurations, with accented Latin."""
    text = "concat_ws(' ', c.chunk_context, c.chunk_text)"
    if normalize:
        plain = f"regexp_replace({text}, :marks, '', 'g')"
        arabic = (f"regexp_replace(regexp_replace(translate({plain}, "
                  f":letters_from || :latin_from, :letters_to || :latin_to), "
                  f":final_ha, :ta_backref, 'g'), :stop_word, :keep, 'g')")
        other = f"translate({plain}, :letters_from || :ta, :letters_to || :ha)"
        text = (f"CASE WHEN p.text_search_language IN {ARABIC_CONFIGS} "
                f"THEN {arabic} ELSE {other} END")
    latin_from, latin_to = _latin_folding()
    op.get_bind().execute(sa.text(
        f"UPDATE chunks AS c SET search_vector = "
        f"to_tsvector(p.text_search_language::regconfig, {text}) "
        f"FROM projects AS p WHERE p.project_id = c.project_id "
        f"AND (c.chunk_text ~ :has_arabic OR c.chunk_context ~ :has_arabic "
        f"OR (p.text_search_language IN {ARABIC_CONFIGS} "
        f"AND (c.chunk_text ~ :has_latin OR c.chunk_context ~ :has_latin)))"),
        {"marks": MARKS, "letters_from": LETTERS_FROM, "letters_to": LETTERS_TO,
         "latin_from": latin_from, "latin_to": latin_to,
         "stop_word": _stop_word_pattern(), "keep": "\\1",
         "ta": TA_MARBUTA, "ha": HA, "final_ha": FINAL_HA, "ta_backref": TA_MARBUTA + "\\1",
         "has_arabic": HAS_ARABIC, "has_latin": HAS_ACCENTED_LATIN})


def upgrade() -> None:
    """Upgrade schema."""
    # Postgres' arabic leaves English words unstemmed (and keeps their stop
    # words), and Arabic documents often hold English terms: arabic_english
    # stems them as english does (Postgres sends plain-ASCII words to
    # english_stem, the others to arabic_stem). The default for new projects;
    # existing projects keep their language.
    op.execute("CREATE TEXT SEARCH CONFIGURATION arabic_english (COPY = pg_catalog.arabic)")
    op.execute("ALTER TEXT SEARCH CONFIGURATION arabic_english ALTER MAPPING FOR "
               "asciiword, asciihword, hword_asciipart WITH english_stem")
    # Queries are normalized from now on: so must the chunks it changes.
    _rebuild(normalize=True)


def downgrade() -> None:
    """Downgrade schema."""
    # Projects on arabic_english go back to arabic.
    op.execute("UPDATE projects SET text_search_language = 'arabic' "
               "WHERE text_search_language = 'arabic_english'")
    op.execute("UPDATE chunks AS c SET search_vector = to_tsvector('arabic', "
               "concat_ws(' ', c.chunk_context, c.chunk_text)) FROM projects AS p "
               "WHERE p.project_id = c.project_id AND p.text_search_language = 'arabic'")
    _rebuild(normalize=False)
    op.execute("DROP TEXT SEARCH CONFIGURATION arabic_english")
