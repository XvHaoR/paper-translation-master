"""Regression cases from missed algorithms, proof lines and programming examples."""
import ast

import pymupdf as pm
import pytest

from app.models.ir import Block, BlockContent, BlockType as T
from app.parsing.native_lines import assign_lines
from app.parsing.ocr_gaps import recover_ocr_gaps
from app.services.paper_semantics import prepare_blocks


PAGES = [{"number": 1, "width": 500, "height": 500}]


def item(id_, text, kind=T.PARAGRAPH, box=(.08, .45, .47, .52)):
    return Block(id=id_, page=1, type=kind, bbox=list(box), content=BlockContent(text=text))


def test_missing_ruled_program_is_added_once_at_position_without_reordering_other_column():
    with pm.open() as pdf:
        page = pdf.new_page(width=500, height=500)
        for y in (50, 70, 162):
            page.draw_line((35, y), (235, y), width=.6)
        for n, text in enumerate(["Algorithm 1: Demo", "Input: v", "for t in S do", "return t", "end"]):
            page.insert_text((40 + (18 if n == 3 else 0), 64 + 20*n), text, fontsize=10)
        page.insert_text((275, 96), "Other column", fontsize=10)
        rest = [item("right", "Other column", box=(.54,.16,.89,.23)), item("after","Some prose")]
        result = recover_ocr_gaps(rest, pdf, PAGES)
        assert [b.type for b in result] == [T.PARAGRAPH, T.ALGORITHM, T.PARAGRAPH]
        block = result[1]
        assert block.quality.needs_review
        assert "Other" not in block.content.text and "\n   " in block.content.text
        assert result == recover_ocr_gaps(result, pdf, PAGES)
        for kind in (T.FIGURE, T.TABLE, T.PARAGRAPH):
            covered = [item("covered", "Already present", kind, (.05,.09,.49,.33)), *rest]
            assert recover_ocr_gaps(covered, pdf, PAGES) == covered


def test_missing_proof_line_has_its_own_anchor_and_is_not_duplicated_or_taken_from_a_parallel_column():
    with pm.open() as pdf:
        page = pdf.new_page(width=500, height=500)
        text = "We can now verify the assertion."
        page.insert_text((45, 164), text, fontsize=10)
        page.insert_text((274, 164), "This belongs in the other column.", fontsize=10)
        eqs = [item("a", "", T.EQUATION_BLOCK, (.21,.24,.38,.30)),
               item("b", "", T.EQUATION_BLOCK, (.19,.35,.4,.4))]
        result = recover_ocr_gaps(eqs, pdf, PAGES)
        gap = result[1]
        assert gap.id == "a-gap" and gap.content.text == text
        assert gap.bbox[2] < .5 and gap.source.page == 1
        assert recover_ocr_gaps(result, pdf, PAGES) == result
        assert recover_ocr_gaps(eqs, pdf, [{"number":1,"width":700,"height":500}]) == eqs
        with_text = [*eqs, item("covered", text)]
        assert recover_ocr_gaps(with_text, pdf, PAGES) == with_text
        page.set_rotation(90)
        assert recover_ocr_gaps(eqs, pdf, PAGES) == eqs


@pytest.mark.parametrize("hidden,math", [(True, False), (False, True)])
def test_invisible_layers_and_equation_fragments_do_not_turn_into_prose(hidden, math):
    with pm.open() as pdf:
        page = pdf.new_page(width=500, height=500)
        page.insert_text((45, 164), "We can now prove " + ("x=y+2" if math else "the claim"),
                         fontsize=10, render_mode=3 if hidden else 0)
        eqs = [item("a", "", T.EQUATION_BLOCK, (.21,.24,.38,.30)),
               item("b", "", T.EQUATION_BLOCK, (.19,.35,.4,.4))]
        assert recover_ocr_gaps(eqs, pdf, PAGES) == eqs


LISTING = "# Select values\nscores = x[:,::-1]\nfor a in scores:\n    ranks = np.sort(a)"
MISREAD = LISTING.replace("::-1", "-:1")


def _insert(page, font="cour"):
    for n, s in enumerate(LISTING.splitlines()):
        x = 40 + (24 if s.startswith("    ") else 0)
        page.insert_text((x, 60+13*n), s.strip(), fontname=font, fontsize=10)


def test_listing_uses_printed_syntax_for_ocr_and_native_preserving_indentation_and_source(tmp_path):
    with pm.open() as pdf:
        page = pdf.new_page(width=500, height=500)
        _insert(page)
        boxes = [{"x0":36,"y0":47,"x1":181,"y1":103,"boxclass":"text"}]
        assert not assign_lines(page, boxes)
        assert boxes[0]["boxclass"] == "code"
        assert boxes[0]["_native"] == LISTING
        pdf.save(tmp_path / "original.pdf")
    data = {"document":{"parser":{"name":"paddleocr-vl-official"}}, "pages":PAGES}
    block = item("code", MISREAD, T.ALGORITHM, (.07,.09,.35,.21))
    block.source.text = MISREAD
    result, = prepare_blocks([block], data, tmp_path)
    assert result.type is T.CODE and result.content.text == result.content.native_text == LISTING
    assert result.source.text == MISREAD and block.content.text == MISREAD
    ast.parse(result.content.text)
    assert prepare_blocks([result], data, tmp_path) == [result]
    assert prepare_blocks([block], {**data, "editor_prepared":True}, tmp_path)[0].content.text == MISREAD
    block.placement = "manual"
    assert prepare_blocks([block], data, tmp_path)[0].content.text == MISREAD


def test_unrelated_or_non_monospace_glyphs_cannot_overwrite_code():
    for font, raw in (("helv", MISREAD), ("cour", "# Select unrelated data\nx = y")):
        with pm.open() as pdf:
            page = pdf.new_page(width=500,height=500)
            _insert(page, font)
            candidate = item("code", raw, T.CODE, (.07,.09,.35,.21))
            result, = recover_ocr_gaps([candidate], pdf, PAGES)
            assert result.content.text == raw and not result.content.native_text


def test_native_code_markdown_keeps_operators_in_fenced_blocks():
    from app.rendering.markdown_exporter import render_markdown
    code = item("source", "good = (x <= 7) & (x > 2)", T.CODE)
    code.source.raw_ref = "native-layout"
    assert code.content.text in render_markdown([code])


@pytest.mark.parametrize("tail,change", [(r"When $ y \leq x $;", True), ("When y < xk:", True),
                                         ("When z < xk:", False), ("When y > x:", False),
                                         ("When y < xj:", False), ("When y < xk: an example", False)])
def test_visible_index_and_same_inequality_direction_required(tail, change):
    with pm.open() as doc:
        page = doc.new_page(width=500, height=500)
        start = 50
        for s, size, shift in [("When y < x", 10, 0), ("k", 7, 2), (":", 10, 0)]:
            page.insert_text((start, 100+shift), s, fontsize=size)
            start += pm.get_text_length(s, fontsize=size)
        raw = "Earlier explanation. " + tail
        block = item("condition", raw, box=(.08,.08,.47,.206))
        result, = recover_ocr_gaps([block], doc, PAGES)
        if not change:
            assert result.content.text == raw
            return
        assert result.content.text == "Earlier explanation. When $ y < x_{k} $:"
        assert result.source.text == raw and result.content.text_repairs[0]["before"] == tail
        assert result.quality.needs_review == ("leq" in tail)
        recover_ocr_gaps([result], doc, PAGES)
        assert len(result.content.text_repairs) == 1
