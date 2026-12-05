"""Right-to-left PDF text rebuilt from character positions (pdf_rtl)."""
import re
from pathlib import Path

import pytest

from fakes import write_pdf
from stores.loaders.providers import pdf_rtl
from stores.loaders.providers.PDFLoader import PDFLoader
from stores.loaders.providers.pdf_rtl import is_mark, rtl_page_text

FIXTURE = Path(__file__).parent.parent / "fixtures" / "arabic_text_layer.pdf"
WIDTH, GAP = 5.0, 3.0


def drawn(cells, y=700.0, order="ltr"):
    """Characters of one line as a PDF draws them: ``cells`` left to right,
    a cell's letters sharing one box (a ligature), its marks on top of it,
    " " a space between words (pdfium gives spaces a box of no width, not
    always in the gap). ``order`` is the order pdfium lists them in."""
    chars, x = [], 100.0
    for cell in cells:
        if cell == " ":
            space = (x + GAP, y + 2, x + GAP, y + 2)
            chars.append([(" ", space, space)])
            x += GAP
            continue
        box = (x, y, x + WIDTH, y + 10)
        mark = (x + 1, y + 10, x + WIDTH - 1, y + 12)
        chars.append([(ch, mark if is_mark(ch) else box, mark if is_mark(ch) else box)
                      for ch in cell])
        x += WIDTH
    if order == "rtl":
        chars.reverse()
    return [char for cell in chars for char in cell]


def line(text, y=700.0, order="ltr"):
    """``text`` as drawn left to right, one letter (with its marks) per cell."""
    cells = []
    for ch in text:
        if is_mark(ch) and cells:
            cells[-1] += ch
        else:
            cells.append(ch)
    return drawn(cells, y, order)


BREAK = [("\r", None, None), ("\n", None, None)]


@pytest.mark.parametrize("visual, logical", [
    # Latin words and numbers inside an Arabic line read left to right.
    (".2023 ذنم PostgreSQL مدختسي", "يستخدم PostgreSQL منذ 2023."),
    ("مويلا info@example.com ربع انلسار", "راسلنا عبر info@example.com اليوم"),
    ("22.6 ىربكلا ةرهاقلا", "القاهرة الكبرى 22.6"),
    # Two numbers with a space between are two runs.
    ("20 و 10 نيب", "بين 10 و 20"),
    # Brackets and quotes are drawn mirrored.
    (".(دقن) ةرجألا", "الأجرة (نقد)."),
    ("«ةعرجلا» :بيبطلا", "الطبيب: «الجرعة»"),
    # Marks stay on their letter; fathatan on the alef moves before it.
    ("رٌونُ", "نُورٌ"),
    ("اًموي", "يومًا"),
    # Hebrew too.
    ("42 רפסמה םע", "עם המספר 42"),
])
def test_a_right_to_left_line_reads_in_order(visual, logical):
    for order in ("ltr", "rtl"):  # whichever order the producer drew them in
        assert rtl_page_text(line(visual, order=order)) == logical


def test_an_arabic_word_in_an_english_line():
    assert rtl_page_text(line("The word باتك means book.")) == "The word كتاب means book."


def test_lines_without_right_to_left_letters_are_kept():
    chars = line("Cairo 2023") + BREAK + line("x  y", y=680)
    assert rtl_page_text(chars) == "Cairo 2023\nx  y"  # pdfium's text as it is


def test_pieces_of_one_line_are_joined_in_reading_order():
    # Chrome splits words at tanween; pdfium lists the pieces left to right.
    first = line("دعب ىلع", y=720)
    pieces = [drawn(["ن", "م", " ", "ا"], y=700), drawn(["رً"], y=700),
              drawn(["ت", "م", "و", "ل", "ي", "ك", " ", "و", "ح", "ن"], y=700)]
    x = 100.0
    for piece in pieces:  # place them side by side, left to right
        shift = x - piece[0][1][0]
        for index, (ch, box, loose) in enumerate(piece):
            moved = (box[0] + shift, box[1], box[2] + shift, box[3])
            piece[index] = (ch, moved, moved)
        x = max(box[2] for _, box, _ in piece) + 0.0
    chars = first + BREAK + pieces[0] + BREAK + pieces[1] + BREAK + pieces[2]
    assert rtl_page_text(chars).splitlines() == ["على بعد", "نحو كيلومترًا من"]


@pytest.mark.parametrize("stored", ["مل", "لم"])
def test_ligature_letters_start_with_the_lam(stored):
    # A lam-meem glyph: Chrome's text lists its letters backwards, others not.
    chars = drawn(["ة", "خ", "ر", "ؤ", stored, "ا"])
    assert rtl_page_text(chars) == "المؤرخة"


def test_other_ligatures_follow_the_page():
    # Two ligatures, lam-meem and hah-jeem: the lam-meem is listed
    # backwards, so the hah-jeem is taken to be backwards too.
    backwards = drawn(["جح", " ", "مل", "ا"])
    assert rtl_page_text(backwards) == "الم حج"
    forwards = drawn(["حج", " ", "لم", "ا"])
    assert rtl_page_text(forwards) == "الم حج"


def text_of(path, **settings):
    from types import SimpleNamespace
    loaded = PDFLoader(SimpleNamespace(PDF_REMOVE_HEADERS_FOOTERS=False, **settings))
    return [section.text for section in loaded.load(str(path), path.name).sections]


def strip_marks(text):
    return re.sub("[ً-ْ]", "", text)


def test_an_arabic_pdf_from_chrome_loads_in_reading_order():
    pytest.importorskip("pypdfium2")
    lines = text_of(FIXTURE)[0].splitlines()
    assert lines[:3] == [
        "دليل السفر إلى مصر",
        "تقع الأقصر على بعد نحو ٦٥٠ كيلومترًا جنوبًا، وتكلف التأشيرة ٢٥ دولارًا أمريكيًا (نقدًا).",
        "يستخدم المشروع PostgreSQL مع Graph RAG منذ عام 2023.",
    ]
    # Fully vocalised text: the letters are right; Chrome's boxes put a few
    # harakat on the neighbouring letter.
    assert lines[3].startswith("العِلْمُ نُورٌ")
    assert strip_marks(lines[3]) == "العلم نور والجهل ظلام."


def test_pypdf_text_is_kept_when_pdfium_fails(monkeypatch):
    pytest.importorskip("pypdfium2")

    def broken(*args):
        raise RuntimeError("no pdfium")

    monkeypatch.setattr(PDFLoader, "_pdfium_page", staticmethod(broken))
    text = text_of(FIXTURE)[0]
    assert "مصر إلى السفر دليل" in text  # pypdf's visual order, but nothing lost


def test_english_pages_do_not_use_pdfium(tmp_path, monkeypatch):
    def unused(*args):
        raise AssertionError("pdfium was used for an English page")

    monkeypatch.setattr(PDFLoader, "_pdfium_page", staticmethod(unused))
    path = tmp_path / "english.pdf"
    write_pdf(path, ["Cairo is the capital of Egypt and its largest city."])
    assert text_of(path) == ["Cairo is the capital of Egypt and its largest city."]


def test_without_pypdfium2_the_pypdf_text_is_used(monkeypatch):
    import importlib.util
    real = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec",
                        lambda name, *a: None if name == "pypdfium2" else real(name, *a))
    assert "مصر إلى السفر دليل" in text_of(FIXTURE)[0]


def test_characters_without_a_box_are_skipped():
    chars = line("دقن") + [(" ", None, None)] + BREAK
    assert pdf_rtl.rtl_page_text(chars) == "نقد"
