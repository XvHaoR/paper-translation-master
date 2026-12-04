import fitz
import pytest

from app.models.ir import Block, BlockContent, BlockType
from app.services.figure_export import export_figures


def block(id_, kind, box, order, *, label="", text=None, image=None):
    return Block(id=id_, page=1, type=kind, layout_label=label, bbox=box, order=order,
                 content=BlockContent(text=text, image_path=image))


@pytest.fixture
def source(tmp_path):
    root = tmp_path / "source"
    (root / "assets").mkdir(parents=True)
    with fitz.open() as pdf:
        page = pdf.new_page(width=600, height=600)
        for name, color, rect in (
            ("left", (1, 0, 0), fitz.Rect(60, 60, 290, 282)),
            ("right", (0, 0, 1), fitz.Rect(310, 60, 540, 282)),
        ):
            page.draw_rect(rect, color=color, fill=color)
            page.get_pixmap(clip=rect).save(root / "assets" / f"{name}.png")
        page.insert_text((220, 294), "Shared key")
        pdf.save(root / "original.pdf")
    blocks = [
        block("left", BlockType.FIGURE, [.1, .1, .484, .47], 0, image="assets/left.png"),
        block("right", BlockType.FIGURE, [.516, .1, .9, .47], 1, image="assets/right.png"),
        block("key", BlockType.FOOTNOTE, [.35, .476, .6, .495], 2,
              label="vision_footnote", text="Shared key"),
        block("caption", BlockType.CAPTION, [.09, .5, .49, .56], 3,
              label="figure_title", text="Fig. 2 | A group of charts with"),
        block("continuation", BlockType.CAPTION, [.51, .5001, .91, .56], 4,
              label="figure_title", text="a shared key."),
        block("body", BlockType.PARAGRAPH, [.09, .6, .49, .7], 5, text="Body text."),
    ]
    data = {"document": {"parser": {"name": "paddleocr-vl-official", "version": "PaddleOCR-VL-1.8"}},
            "pages": [{"number": 1, "width": 600, "height": 600}]}
    return root, blocks, data


def test_compound_figure_keeps_separate_caption_anchors_and_full_pdf_region(source, tmp_path):
    root, blocks, data = source
    output = tmp_path / "output"
    figure, first, second, body = export_figures(blocks, data, root, output)

    assert [first.id, second.id, body.id] == ["caption", "continuation", "body"]
    assert first.anchor_id == second.anchor_id == figure.id
    assert first.bbox == blocks[3].bbox and second.bbox == blocks[4].bbox
    assert figure.source.regions == [{"page": 1, "bbox": figure.bbox}]
    assert figure.bbox[0] < .1 and figure.bbox[2] > .9 and .495 < figure.bbox[3] < .5
    image = fitz.Pixmap(output / figure.content.image_path)
    assert image.pixel(int(image.width * .25), image.height // 2) == (255, 0, 0)
    assert image.pixel(int(image.width * .75), image.height // 2) == (0, 0, 255)


def test_preceding_body_is_preserved_when_the_figure_starts_mid_page(source, tmp_path):
    root, blocks, data = source
    intro = block("intro", BlockType.PARAGRAPH, [.09, .025, .9, .091], -1, text="Body above the figure.")
    exported = export_figures([intro, *blocks], data, root, tmp_path / "output")
    assert [entry.id for entry in exported] == ["intro", "left", "caption", "continuation", "body"]
    assert exported[1].bbox[1] >= intro.bbox[3]


def test_full_figure_and_nested_panel_yield_one_image(source, tmp_path):
    root, blocks, data = source
    blocks[0].bbox = [.1, .1, .9, .47]
    exported = export_figures(blocks, data, root, tmp_path / "output")
    assert [entry.id for entry in exported] == ["left", "caption", "continuation", "body"]


def test_stacked_figures_keep_their_own_caption_and_asset(source, tmp_path):
    root, blocks, data = source
    first = blocks[:4]
    first[3].bbox[2] = .91
    second = [
        block("upper-chart", BlockType.FIGURE, [.1, .64, .48, .78], 5, image="assets/left.png"),
        block("lower-chart", BlockType.FIGURE, [.52, .64, .90, .78], 6, image="assets/right.png"),
        block("caption-3", BlockType.CAPTION, [.09, .80, .91, .87], 7,
              label="figure_title", text="Fig. 3 | An unrelated compound figure."),
    ]
    figure_2, caption_2, figure_3, caption_3 = export_figures(
        first + second, data, root, tmp_path / "output",
    )
    assert figure_2.bbox[3] < caption_2.bbox[1] < figure_3.bbox[1] < figure_3.bbox[3] < caption_3.bbox[1]
    assert caption_2.anchor_id == figure_2.id and caption_3.anchor_id == figure_3.id
    assert figure_2.content.image_path != figure_3.content.image_path


@pytest.mark.parametrize("blocker", ["different-caption", "table"])
def test_ambiguous_figure_page_keeps_separate_images(source, tmp_path, blocker):
    root, blocks, data = source
    if blocker == "different-caption":
        blocks[4].content.text = "Fig. 3 | A separate chart."
    else:
        blocks.append(block("table", BlockType.TABLE, [.485, .22, .515, .28], 1, text="a table"))
    exported = export_figures(blocks, data, root, tmp_path / "output")
    figures = [entry for entry in exported if entry.type is BlockType.FIGURE]
    assert len(figures) == 2
    assert figures[0].bbox == blocks[0].bbox and figures[1].bbox == blocks[1].bbox
