"""Regression fixtures for split capitalized words and equation crop edges."""
import pymupdf
from app.parsing import line_ownership
from app.parsing.auto_pdf import join_lines
from app.parsing.reading_flow import vocabulary


def test_restore_capitalized_words_only_from_full_document_evidence():
    lexicon = vocabulary("We benchmark a hierarchy with Cross-Attention and TinyNet.")
    assert join_lines("A BENCH-\nMARK FOR TESTS", lexicon) == "A BENCHMARK FOR TESTS"
    assert join_lines("Cross-\nAttention and Tiny-\nNet", lexicon) == "Cross-Attention and TinyNet"
    assert join_lines("Novel-\nBrand", lexicon) == "Novel- Brand"
    assert join_lines("Type-\n2027", lexicon) == "Type- 2027"
    assert join_lines("Tiny-\nNet2", lexicon) == "Tiny- Net2"
    assert join_lines("Tiny-\nNet", vocabulary("TinyNet and Tiny-Net")) == "Tiny-Net"
    assert join_lines("BENCH-\nMARK") == "BENCH- MARK"


def _line(index, text, x, y=93):
    return line_ownership.SourceLine(
        f"{index}.0.0", text, pymupdf.Rect(x, y, x + 6, y + 10), False)


def _box(x0=20, x1=190, label="formula"):
    return dict(x0=x0, x1=x1, y0=100, y1=130, boxclass=label)


def _assign(monkeypatch, lines, boxes):
    monkeypatch.setattr(line_ownership, "_physical_lines", lambda _: iter(lines))
    with pymupdf.open() as doc:
        return line_ownership.assign_lines(doc.new_page(), boxes)


def test_math_operator_and_pair_extend_their_crop_once(monkeypatch):
    lines = [_line(1, "(", 46), _line(2, "∑", 70), _line(3, "x", 77, 108),
             _line(4, ")", 120), _line(5, "∏", 45, 127)]
    owned, missing, stats = _assign(monkeypatch, lines, [_box()])
    assert not missing
    assert owned[0]["source_lines"] == lines
    assert (owned[0]["y0"], owned[0]["y1"]) == (93, 137)
    assert stats["recovered"] == 0 and stats["visual"] == stats["native"] == 5


def test_no_number_prose_lone_or_unrelated_symbols_swallowed(monkeypatch):
    lines = [_line(1, "(", 30), _line(2, "1", 43), _line(3, "Where", 70),
             _line(4, "∑", 220), _line(5, "∫", 55, 91), _line(6, "x", 62, 110)]
    owned, missing, stats = _assign(monkeypatch, lines, [_box()])
    assert owned[0]["source_lines"] == lines[-1:]
    assert [b["source_lines"][0] for b in missing] == lines[:-1]
    assert stats["recovered"] == 5 and stats["visual"] == 1


def test_dont_take_from_text_box_or_choose_between_competing_equations(monkeypatch):
    lines = [_line(1, "∑", 39), _line(2, "∏", 76),
             _line(3, "a", 45, 108), _line(4, "b", 177, 108)]
    text_box = dict(x0=35, x1=50, y0=92, y1=104, boxclass="text")
    owned, missing, stats = _assign(monkeypatch, lines, [_box(x1=100), _box(x0=65), text_box])
    assert owned[2]["source_lines"] == [lines[0]]
    assert missing[0]["source_lines"] == [lines[1]]
    assert stats["text"] == 1 and stats["recovered"] == 1 and stats["visual"] == 2
