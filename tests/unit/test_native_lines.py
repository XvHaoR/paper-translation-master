"""Synthetic layout tests. Keep the user's paper corpus out of the repository."""
import hashlib

import pymupdf
import pytest

from app.models.ir import BlockType
from app.parsing.auto_pdf import _table_html, join_lines, parse_document
from app.parsing.native_lines import _encoding_differences, _line_text, assign_lines
from app.parsing.tex_encoding import repair_tex_mapping


def test_skip_only_large_faint_diagonal_overlay():
    from app.parsing.native_lines import _deduplicated_lines

    with pymupdf.open() as doc:
        page = doc.new_page(width=400, height=600)
        for text, angle, alpha, size in [
            ("OVERLAY", 45, .11, 48), ("TITLE", 45, 1, 48),
            ("VERTICAL", 90, .11, 48), ("Axis", 45, .11, 11),
        ]:
            point = pymupdf.Point(45, 465)
            page.insert_text(point, text, fontsize=size,
                             morph=(point, pymupdf.Matrix(angle)), fill_opacity=alpha)
        lines = {row[1] for group in _deduplicated_lines(page) for row in group}
        assert lines == {"TITLE", "VERTICAL", "Axis"}


def test_invalid_shared_tex_map_never_removed_from_cjk_or_custom_fonts():
    from unittest.mock import Mock

    doc = Mock()
    doc.get_page_fonts.return_value = [
        (i, "pfa", kind, name) for i, (kind, name) in enumerate([
            ("Type1", "ABCDEF+CMR10"), ("Type1", "CJK"), ("Type0", "CMR10"),
            ("Type1", "CMTT10"), ("Type1", "CMBX10"), ("Type1", "CMR9"),
        ], 1)
    ]

    def key(ref, entry):
        if entry == "Length":
            return "int", "99"
        if (entry == "Encoding" and ref != 4) or (entry == "FontDescriptor/FontFile" and ref == 5):
            return "null", "null"
        return "xref", ("40" if ref == 6 else "30") + " 0 R"

    doc.xref_get_key.side_effect = key
    doc.xref_stream.side_effect = lambda ref: (
        b"/TeX-Uniff-0 1 beginbfrange <00> <FF> <FF00> endbfrange" +
        (b" 1 beginbfchar <32> <2000> endbfchar" if ref == 40 else b""))
    assert repair_tex_mapping(doc, [1, 2]) == 1
    doc.xref_set_key.assert_called_once_with(1, "ToUnicode", "null")


def test_layout_uses_only_dedicated_pagination_artifacts(monkeypatch):
    import app.parsing.native_layout as layout

    ops = b"q\n/Artifact <</Subtype/Watermark /Type /Pagination>> BDC\n/Fm0 Do\nEMC\nQ"
    assert layout._is_watermark_form(ops)
    assert not layout._is_watermark_form(ops + b"\n/OtherContent Do")
    assert not layout._is_watermark_form(ops.replace(b"/Watermark", b"/Header"))
    assert not layout._is_watermark_form(b"BT (paper) Tj ET\n" + ops)
    assert not layout._is_watermark_form(ops + ops)
    with pymupdf.open() as source, pymupdf.open() as document:
        point = pymupdf.Point(45, 465)
        source.new_page(width=400, height=600).insert_text(
            point, "OVERLAY", fontsize=48, morph=(point, pymupdf.Matrix(45)), fill_opacity=.12)
        page = document.new_page(width=400, height=600)
        page.show_pdf_page(page.rect, source, 0)
        form = page.get_xobjects()[0][0]
        document.update_stream(form, ops)
        data = {"blocks": [{"lines": [{"dir": [.707, -.707], "bbox": (20, 50, 220, 250),
                                       "spans": [{"alpha": 30, "size": 48}]}]}]}
        def inspect(scratch, index):
            assert scratch is not document and index == 0
            assert scratch.xref_stream(scratch[0].get_xobjects()[0][0]) == b"q Q"
            return [{"boxclass": "text"}]
        monkeypatch.setattr(layout, "_layout", inspect)
        assert layout.layout_boxes(page, data)[0]["boxclass"] == "text"
        assert document.xref_stream(form) == ops


def test_parallel_caption_regions_and_bilingual_abstract_boundaries():
    from app.models.ir import Block, BlockContent
    from app.parsing.native_layout import refine_labels
    from app.parsing.reading_flow import classify_front_matter

    with pymupdf.open() as doc:
        page = doc.new_page()
        media = region(105, 202, "table", 25, 440)
        labels = region(205, 220, "section-header", 40, 390)
        labels["_short_lines"] = [(pymupdf.Rect(245, 205, 327, 220), "表 3：处理组"),
                                  (pymupdf.Rect(42, 205, 130, 220), "表 2：对照组")]
        result = refine_labels(page, [media, labels])
        assert [b["boxclass"] for b in result] == ["table", "caption", "caption"]
        assert result[1]["_native"].startswith("表 2") and result[1]["x1"] < result[2]["x0"]
    texts = ["摘要", "中文段落", "关键词：示例", "Abstract", "An example.", "Introduction", "Prose."]
    blocks = [Block(id=f"b{i}", type=BlockType.PARAGRAPH, page=1, content=BlockContent(text=text))
              for i, text in enumerate(texts)]
    classify_front_matter(blocks, set())
    assert [b.content.text for b in blocks if b.type is BlockType.ABSTRACT] == ["中文段落", "An example."]


def region(y1, y2, label="text", x1=35, x2=260):
    return dict(x0=x1, x1=x2, y0=y1, y1=y2, boxclass=label)


def test_adjacent_bounds_share_no_glyphs_and_discard_only_tiny_margin_metadata():
    with pymupdf.open() as doc:
        p = doc.new_page(width=400, height=600)
        p.insert_text((50, 10), "internal-production-code", fontsize=2)
        p.insert_text((50, 100), "Our results", fontsize=10)
        p.insert_text((50, 111), "Subsequent paragraph.", fontsize=10)
        p.insert_text((50, 243), "A missed sentence.", fontsize=10)
        boxes = [region(91, 103, "section-header"), region(103, 114)]
        # The old, expanded text box also included the next line.
        assert "Subsequent" in p.get_textbox(pymupdf.Rect(35, 90, 260, 104))
        missed = assign_lines(p, boxes)
        assert [b["_native"] for b in boxes] == ["Our results", "Subsequent paragraph."]
        assert [b["_native"] for b in missed] == ["A missed sentence."]


def test_script_position_and_real_glyph_codes():
    def run(text, offset=0, size=10):
        return dict(size=size, text=text, origin=(0, 100+offset))
    line = {"spans": [run("CO"), run("2", 2, 6), run(" flux in g m"), run("−2", -3, 6),
                      run(", treatment "), run("5", 0, 7)]}
    assert _line_text(line) == "CO₂ flux in g m⁻², treatment 5"
    assert _encoding_differences("[49/Delta1 50/.notdef 80/summationtext 82/integraltext]") == {
        49: "Δ", 80: "∑", 82: "∫"}
    assert _encoding_differences("[49/Unrecognized 176/test]") == {}
    assert join_lines("under\u00ad\nstanding") == "understanding"
    assert join_lines("https://example.org/\narchive") == "https://example.org/archive"
    assert join_lines("これは\n実験。") == "これは実験。"


def test_merged_cells_use_geometry_and_never_consume_real_values():
    table = {"extract": [["Group", None, "Value"], ["Case", "Alpha", 0], [None, "Beta", "−1.3"]],
             "cells": [[[0, 0, 20, 10], None, [20, 0, 30, 10]],
                       [[0, 10, 10, 30], [10, 10, 20, 20], [20, 10, 30, 20]],
                       [None, [10, 20, 20, 30], [20, 20, 30, 30]]]}
    result = _table_html(None, table)
    assert '<td colspan="2">Group</td>' in result
    assert '<td rowspan="2">Case</td>' in result
    assert "<td>0</td>" in result and "−1.3" in result
    table["extract"][0][1] = "Never lost"
    result = _table_html(None, table)
    assert "Never lost" in result and "colspan" not in result


@pytest.mark.skipif(not hasattr(pymupdf.Document, "to_json"), reason="requires the layout extra")
def test_page_local_layout_failure_recovers_text_with_preview_and_keeps_pdf(tmp_path, monkeypatch):
    file = tmp_path / "layout.pdf"
    with pymupdf.open() as d:
        page = d.new_page()
        page.insert_text((70, 100), "Recover the native words on this page.")
        d.save(file)
    digest = hashlib.sha256(file.read_bytes()).hexdigest()
    def fail(*args, **kwargs):
        raise ValueError("Broken layout")
    monkeypatch.setattr(pymupdf.Document, "to_json", fail)
    ir, warnings = parse_document(file, tmp_path, "recovery", [1])
    assert any("ValueError" in w for w in warnings)
    text, preview = ir.blocks
    assert text.content.text == "Recover the native words on this page."
    assert text.source.regions[0]["bbox"] == text.bbox
    assert text.id != preview.id and preview.type is BlockType.FIGURE
    assert (tmp_path / preview.content.image_path).is_file() and preview.quality.needs_review
    assert hashlib.sha256(file.read_bytes()).hexdigest() == digest


def test_abstract_columns_skip_correspondence_but_keep_all_locations():
    from app.models.ir import Block, BlockContent, SourceInfo
    from app.parsing.reading_flow import classify_front_matter, reconstruct
    from app.rendering.markdown_exporter import render_markdown
    from app.services.translation_export import reader_page
    def block(bid, text, box, kind=BlockType.PARAGRAPH):
        return Block(id=bid, type=kind, page=1, bbox=box, content=BlockContent(text=text),
                     source=SourceInfo(text=text, regions=[{"page": 1, "bbox": box}]))
    blocks = [
        block("h", "Abstract", [.1,.12,.43,.2], BlockType.HEADING),
        block("a", "We present an analysis of", [.1,.21,.43,.76]),
        block("n", "Correspondence to: Editor", [.1,.82,.43,.92]),
        block("b", "two distinct outcomes.", [.52,.21,.94,.26]),
        block("k", "Key-words: Test", [.52,.27,.94,.39]),
        block("i", "Introduction", [.52,.4,.94,.45], BlockType.HEADING),
    ]
    classify_front_matter(blocks, set())
    ordered = reconstruct(blocks)
    assert ordered[1].type is BlockType.ABSTRACT
    assert ordered[1].content.text.endswith("of two distinct outcomes.")
    assert len(ordered[1].source.regions) == 2
    assert ordered[2].type is BlockType.PARAGRAPH
    assert ordered[-1].type is BlockType.FOOTNOTE
    md = render_markdown(ordered)
    assert md.count("## Abstract") == 1
    assert reader_page("Example", "en", md, blocks=ordered).count("<h2>Abstract</h2>") == 1
