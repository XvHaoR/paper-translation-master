"""Small, redistributable analogues of ruled, split and scanned algorithms."""
import pymupdf
import pytest

from app.models.ir import Block, BlockContent, BlockType as T
from app.parsing.native_lines import assign_lines
from app.parsing.page_strategy import map_label_to_block_type
from app.parsing.pseudocode import recover_algorithms
from app.rendering.markdown_exporter import render_markdown
from app.services.ocr_edit import active_blocks, editor_payload
from app.services.paper_semantics import prepare_blocks
from app.services.translation_export import _export_blocks, reader_page
from app.services.translator import translatable


def block(key, text, kind=T.PARAGRAPH, box=(.08,.2,.46,.45), label="text", page=1):
    return Block(id=f"b{key}", page=page, type=kind, layout_label=label, order=key, bbox=list(box),
                 content=BlockContent(text=text))


BODY = "Input: $X$\nfor i in X do\n    if i < 0 then\n        return $g_i$\n    end\nend"


@pytest.mark.parametrize("label", ["algorithm", "algorithm_body", "pseudocode", "pseudo_code"])
def test_unknown_ir_becomes_searchable_and_is_never_prose(tmp_path, label):
    assert map_label_to_block_type(label) == "algorithm"
    item = block(1, BODY, T.UNKNOWN, label=label)
    result = _export_blocks({"editor_prepared": True, "blocks": [item.model_dump(mode="json")]},
                            tmp_path, tmp_path / "export")
    assert result[0].type is T.ALGORITHM
    assert result[0].content.text == BODY
    assert not translatable(result[0].model_dump(mode="json"))
    html = reader_page("Sample", "en", "", blocks=result)
    assert 'data-block-type="algorithm"' in html
    assert 'data-latex="g_i"' in html
    assert 'data-code-source=' in html
    assert "    if i &lt; 0 then" in html


def test_legacy_prepared_split_keeps_both_anchors_and_protects_body(tmp_path):
    title = block(1, "Algorithm 4: Range query", box=(.08,.18,.32,.21))
    body = block(2, BODY)
    rows = {"editor_prepared": True, "blocks": [b.model_dump(mode="json") for b in (title, body)]}
    result = _export_blocks(rows, tmp_path, tmp_path)
    assert [(b.id, b.type) for b in result] == [("b1", T.PARAGRAPH), ("b2", T.ALGORITHM)]
    assert not translatable(result[1].model_dump(mode="json"))
    rows["blocks"][1]["placement"] = "manual"
    assert _export_blocks(rows, tmp_path, tmp_path)[1].type is T.PARAGRAPH


def test_numbered_institutions_are_not_pseudocode():
    text = ("127 Example Institute, Madrid, Spain\n128 Northern University, York, UK\n"
            "129 South Campus, Example City, USA")
    item = block(1, text, T.UNKNOWN, label="algorithm")
    item.content.image_path = "assets/media/source.png"
    result, = recover_algorithms([item])
    assert result.type is T.LIST and result.content.items == text.splitlines()
    assert result.layout_label == "affiliation_list"
    html = reader_page("Sample", "en", "", blocks=[result])
    assert "127 Example Institute" in html and "129 South Campus" in html
    assert 'data-code-source=' not in html and "assets/media/source.png" in html
    original = block(2, text, T.ALGORITHM)
    original.placement = "manual"
    assert recover_algorithms([original])[0].type is T.ALGORITHM


@pytest.mark.parametrize("first", ["Algorithm 1: University matching", "1 let campus := university, rank",
                                  "12 Department of Computing, Example City", "1 return a result, rank"])
def test_affiliation_detection_requires_consistent_numbered_addresses(first):
    text = first + "\n2 College campus, USA\n3 University office, UK"
    assert recover_algorithms([block(1, text, T.ALGORITHM)])[0].type is T.ALGORITHM


def test_repeated_math_alternatives_are_translatable_not_procedure_steps():
    text = "Linear: $f(x) = a x$\nQuadratic: $f(x) = a x^2$"
    result, = recover_algorithms([block(1, text, T.ALGORITHM)])
    assert result.type is T.LIST and result.content.items == text.splitlines()
    assert translatable(result.model_dump(mode="json"))
    body, = recover_algorithms([block(1, "Input: $a=1$\nOutput: $a=2$", T.ALGORITHM)])
    assert body.type is T.ALGORITHM


def test_ambiguous_assignment_warns_without_rewriting_copy_or_file_names():
    from bs4 import BeautifulSoup
    text = "Algorithm 9: example\n    a_L ← $h_i$ + x_jk\n    b ← = a_L    # a_b.dat file_name"
    result, = recover_algorithms([block(1, text, T.ALGORITHM)])
    assert result.quality.needs_review
    result.content.image_path = "assets/media/original.png"
    page = BeautifulSoup(reader_page("Demo", "en", "", blocks=[result]), "html.parser")
    assert page.select_one(".pl-program")["data-code-source"] == text
    assert page.select_one(".pl-program-original[open]")
    assert [n.text for n in page.select(".pl-program-body sub")] == ["L", "jk", "L"]
    assert "a_b.dat file_name" in page.select_one(".pl-program-body").text
    assert not BeautifulSoup(reader_page("Demo", "en", "", blocks=[block(1,text,T.CODE)]), "html.parser").select("sub")


def test_split_header_and_indented_body_keep_two_regions_and_stable_id(tmp_path):
    title = block(1, "Algorithm 4: Range query", box=(.08,.18,.32,.21))
    body = block(2, BODY)
    after = block(3, "Ordinary prose continues here.")
    rows = prepare_blocks([title, body, after], {}, tmp_path)
    assert len(rows) == 2 and rows[0].type is T.ALGORITHM and rows[1] == after.model_copy(update={"order":1})
    assert rows[0].id == title.id and rows[0].content.text == title.content.text + "\n" + BODY
    assert [r["bbox"] for r in rows[0].source.regions] == [title.bbox, body.bbox]
    assert prepare_blocks(rows, {}, tmp_path) == rows
    assert title.type is T.PARAGRAPH and body.content.text == BODY


def test_prose_cross_reference_and_separate_columns_do_not_merge():
    title = block(1, "Algorithm 2 is discussed in the following text.", box=(.56,.1,.9,.19))
    for other in (block(2, BODY), block(2, BODY, page=2, box=(.56,.2,.9,.35)),
                  block(2,"For each study, we used a separate sample.\nNo further effect.",box=(.56,.2,.9,.35))):
        assert recover_algorithms([title, other]) == [title, other]
        assert other.type is T.PARAGRAPH
    body = block(3, BODY, box=(.56,.2,.9,.35))
    body.placement = "manual"
    assert len(recover_algorithms([title, body])) == 2


def test_markdown_and_editor_round_trip_literal_fences_and_script():
    code = 'Algorithm 2: Test\n    <script>alert("x")</script>\n' + chr(96)*3 + "\n    v_1 = u^2"
    item = block(1, code, T.ALGORITHM)
    item.content.image_path = "assets/crops/proof.png"
    md = render_markdown([item])
    assert md.startswith(chr(96)*4 + "pseudocode\n") and code in md
    payload = editor_payload({}, [item])
    edited = active_blocks(payload, {item.id: {"markdown": md}}, [])[0]
    assert edited.content.text == code
    assert edited.content.image_path == item.content.image_path
    html = reader_page("Title","en",md,blocks=[edited])
    assert "<script>alert" not in html and "&lt;script&gt;" in html
    assert 'src="assets/crops/proof.png"' in html
    assert not active_blocks(payload, {item.id: {"deleted": True}}, [])


def test_prose_steps_straddle_display_and_preserve_repeated_numbers_for_translation():
    from bs4 import BeautifulSoup
    first = block(1, "Algorithm 1. 1) Draw a sample. 2) Compute the value $P(X = 2)$ as follows")
    eq = block(2, "", T.EQUATION_BLOCK)
    eq.content.latex = "y = x"
    after = block(3, "3) Repeat this process. 3) Collect each value. 4) Return the results.")
    prose = block(4, "5) More details. 9) Another item.")
    results = recover_algorithms([first, eq, after, prose])
    assert all(b.layout_label == "algorithm_steps" and translatable(b.model_dump(mode="json"))
               for b in (first, after))
    assert prose.layout_label == "text"
    doc = BeautifulSoup(reader_page("Sample","en","",blocks=results), "html.parser")
    assert [e.text for e in doc.select(".pl-step > span")] == ["1)", "2)", "3)", "3)", "4)"]
    assert doc.select_one(".pl-step [data-latex]")


def test_ruled_algorithm_has_one_owner_and_preserves_next_column():
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=500,height=400)
        for y in (50,70,162):
            page.draw_line((35,y),(235,y),width=.6)
        for n,text in enumerate(["Algorithm 1: Demo","Input: v","for t in S do","    return t","end"]):
            page.insert_text((40+(18 if n==3 else 0),64+20*n),text,fontsize=10)
        page.insert_text((275,96),"Other column",fontsize=10)
        page.insert_text((40,195),"Separate paragraph",fontsize=10)
        boxes = [{"x0":32,"y0":48,"x1":462,"y1":166,"boxclass":"picture"},
                 {"x0":30,"y0":182,"x1":235,"y1":204,"boxclass":"text"}]
        assert assign_lines(page,boxes) == []
        assert [b["boxclass"] for b in boxes] == ["algorithm","picture","text"]
        code = boxes[0]["_native"]
        assert "Algorithm 1:" in code and "\n   " in code and "Other" not in code
        assert boxes[1]["_native"] == "Other column" and boxes[2]["_native"] == "Separate paragraph"


def test_program_evidence_is_exported_only_when_available(tmp_path):
    from app.services.figure_export import export_figures
    item = block(1, BODY, T.ALGORITHM)
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=500,height=400)
        page.insert_text((45,100),"Algorithm 2: Test")
        page.insert_text((45,120),"Input: x")
        pdf.save(tmp_path/"original.pdf")
    base = {"pages":[{"number":1,"width":500,"height":400}]}
    dest = tmp_path / "bundle"
    exported = export_figures([item], base,tmp_path,dest)[0]
    assert exported.content.text == BODY and (dest / exported.content.image_path).is_file()
    assert not item.content.image_path
    assert not export_figures([item],{},tmp_path,dest)[0].content.image_path
