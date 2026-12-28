"""Local layout parsing from the PDF text layer, with no 解析 backend.

Coordinates, stable block IDs and original text use the existing reader IR, so
translation and both directions of navigation retain their source anchors.
"""
from __future__ import annotations

from collections import Counter, defaultdict
import html
import json
import math
import re
import time
import unicodedata
from pathlib import Path

import pymupdf

from app.models.ir import (Block, BlockContent, BlockType, DocumentIR, DocumentMeta,
                           PageInfo, QualityInfo, SourceInfo, SourceMethod, block_id)

from app.parsing.reading_flow import PARSER_VERSION
from app.parsing.native_math import equation_regions, mark_formulas, page_formulas
from app.parsing.figure_panels import group_figure_panels
from app.parsing.front_matter_cells import abstract_body, expand_front_matter_cells
from app.parsing.line_ownership import assign_lines
from app.parsing.running_margins import exclude_running_text, running_margins
_SKIP = {"page-header", "page-footer"}
_TYPES = {"title": BlockType.DOCUMENT_TITLE, "section-header": BlockType.HEADING,
          "text": BlockType.PARAGRAPH, "abstract": BlockType.ABSTRACT, "caption": BlockType.CAPTION,
          "reference": BlockType.REFERENCE,
          "list-item": BlockType.LIST, "footnote": BlockType.FOOTNOTE,
          "table": BlockType.TABLE, "formula": BlockType.EQUATION_BLOCK,
          "picture": BlockType.FIGURE, "code": BlockType.CODE}


def readable_text(text: str) -> bool:
    """Assess actual Unicode, not just selectable glyphs or a page character count."""
    chars = [c for c in text if not c.isspace()]
    if not chars:
        return False
    bad = sum(c == "\ufffd" or unicodedata.category(c) in {"Co", "Cs", "Cc"} for c in chars)
    letters = sum(unicodedata.category(c)[0] in {"L", "N"} for c in chars)
    return bad / len(chars) < .03 and letters >= max(2, len(chars) * .25)


def join_lines(text: str, lexicon=None) -> str:
    # A discretionary hyphen at the physical line break joins two pieces of
    # the same word, unlike a literal hyphen in a compound.
    text = re.sub(r"(?<=\w)\u00ad[ \t]*\r?\n[ \t]*(?=\w)", "", text)
    text = text.replace("\u00ad", "")
    from app.parsing.reading_flow import join_text
    result = ''
    for line in text.splitlines():
        result = join_text(result, line, lexicon)
    return re.sub(r"\s+", " ", result).strip()


def _rect(page, box):
    values = [float(box[k]) for k in ("x0", "y0", "x1", "y1")]
    if not all(math.isfinite(v) for v in values):
        raise ValueError("版面坐标无效")
    return pymupdf.Rect(*values) & page.rect


def _bbox(page, rect):
    return [max(0., min(1., value / scale)) for value, scale in
            zip(rect, (page.rect.width, page.rect.height) * 2)]


def _crop(page, rect, root, name):
    rect = (rect + (-1, -1, 1, 1)) & page.rect
    relative = f"assets/crops/{name}.png"
    target = root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    # Bound rendering size even for posters and unusually large PDF pages.
    scale = min(2., 3000 / max(rect.width, rect.height, 1))
    page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), clip=rect, alpha=False).save(target)
    return relative


def _table_html(page, table):
    rows = table.get("extract") or table.get("rows")
    if not isinstance(rows, list):
        rows = [[page.get_textbox(pymupdf.Rect(cell)) if cell else "" for cell in row]
                for row in table.get("cells", [])]
    if not rows or not all(isinstance(row, list) for row in rows):
        return None
    if not any(str(cell or "").strip() for row in rows for cell in row):
        return None
    return "<table>" + "".join("<tr>" + "".join(
        "<td>" + html.escape(str(cell or "")).replace("\n", "<br>") + "</td>"
        for cell in row) + "</tr>" for row in rows) + "</table>"


def _blocks_for_box(page, box, root, index, lexicon=None, formulas=()):
    if box.get('boxclass') == 'formula':
        regions = equation_regions(page, _rect(page, box))
        if regions:
            owned = [[] for _ in regions]
            for line in box.get('source_lines', ()):
                # Equation/prose subareas tile the original crop vertically.
                mid = (line.rect.y0 + line.rect.y1)/2
                part = min(range(len(regions)), key=lambda i:
                           max(regions[i][1].y0-mid, mid-regions[i][1].y1, 0))
                owned[part].append(line)
            for part,(label,rect,raw) in enumerate(regions):
                fragment = dict(zip(('x0','y0','x1','y1'),rect),boxclass=label)
                if 'source_lines' in box:
                    fragment['source_lines'] = owned[part]
                block = _block(page, fragment, root, index, lexicon, formulas,
                               suffix=f'-part{part+1}' if part else '', raw=raw)
                if block is not None:
                    yield block
            return
    block = _block(page, box, root, index, lexicon, formulas)
    if block is not None:
        yield block


def _block(page, box, root, index, lexicon=None, formulas=(), *, suffix='', raw=None):
    label = box.get("boxclass", "text")
    if label in _SKIP:
        return None
    rect = _rect(page, box)
    if rect.is_empty:
        return None
    number = page.number + 1
    bid = block_id(number, index) + suffix
    kind = _TYPES.get(label, BlockType.PARAGRAPH)
    clip = (rect + (-.7, -.7, .7, .7)) & page.rect
    lines = box.get('source_lines')
    if lines is not None:
        raw = '\n'.join(line.text for line in lines)
    elif raw is None:
        raw = page.get_textbox(clip)
    text = join_lines(raw, lexicon)
    content = BlockContent(text=abstract_body(text) if label == 'abstract' else text)
    quality = QualityInfo()
    if kind in {BlockType.FIGURE, BlockType.EQUATION_BLOCK}:
        content = BlockContent(image_path=_crop(page, rect, root, bid),
                               note="原 PDF 公式" if kind is BlockType.EQUATION_BLOCK else None)
    elif kind is BlockType.TABLE:
        table = box.get("table") or {}
        content = BlockContent(html=_table_html(page, table),
                               image_path=_crop(page, rect, root, bid),
                               rows=table.get("row_count"), cols=table.get("col_count"))
    elif not text:
        return None
    elif not readable_text(text) and len(text) > 20:
        quality = QualityInfo(needs_review=True, warnings=["此区域文字层异常，已保留原始图像；请对照 PDF 核对。"])
        kind = BlockType.FIGURE
        content = BlockContent(image_path=_crop(page, rect, root, bid))
    elif formulas and kind in {BlockType.PARAGRAPH, BlockType.ABSTRACT, BlockType.CAPTION, BlockType.LIST}:
        marked, evidence = mark_formulas(raw, clip, formulas, page, bid)
        if evidence:
            content.text = join_lines(marked, lexicon)
            if label == 'abstract':
                content.text = abstract_body(content.text)
            content.inline_math = evidence
    region = {"page": number, "bbox": _bbox(page, rect)}
    if lines:
        region['lines'] = [dict(id=line.id, text=line.text, bbox=_bbox(page, line.rect)) for line in lines]
    if box.get('recovered'):
        quality.needs_review = True
        quality.warnings.append("此行由原文坐标补回，请核对局部顺序。")
    if box.get('uncertain_margin'):
        quality.needs_review = True
        quality.warnings.append("原版面将此块标为页眉或页脚；已按正文位置保留，请核对。")
    return Block(id=bid, type=kind, page=number, order=index, bbox=_bbox(page, rect),
                 layout_label=label, heading_level=min(6, max(2, box.get("header_level") or 2))
                 if kind is BlockType.HEADING else None, content=content, quality=quality,
                 source=SourceInfo(method=SourceMethod.NATIVE, page=number, text=text, raw_ref="native-layout",
                                   regions=[region]))


def _preview(page, root, warning):
    bid = block_id(page.number + 1, 0)
    return Block(id=bid, type=BlockType.FIGURE, layout_label="page-preview",
                 page=page.number + 1, order=0, bbox=[0., 0., 1., 1.],
                 content=BlockContent(image_path=_crop(page, page.rect, root, bid + "-page")),
                 source=SourceInfo(page=page.number + 1),
                 quality=QualityInfo(needs_review=True, warnings=[warning]))


def _insert_missing(boxes, missing):
    # Preserve the layout engine's region/column order. Anchor recovered text to
    # the nearest vertically preceding block in its own horizontal region.
    boxes = list(boxes)
    for extra in sorted(missing, key=lambda b: (b["y0"], b["x0"])):
        candidates = [(i, b) for i, b in enumerate(boxes)
                      if min(b["x1"], extra["x1"]) - max(b["x0"], extra["x0"]) > 0
                      and b["y1"] <= extra["y0"] + 2]
        if candidates:
            index = max(candidates, key=lambda pair: pair[1]["y1"])[0] + 1
        else:
            following = [(i, b) for i, b in enumerate(boxes)
                         if min(b["x1"],extra["x1"]) > max(b["x0"],extra["x0"])
                         and b["y0"] >= extra["y1"]-2]
            index = min(following, key=lambda pair: pair[1]["y0"])[0] if following else len(boxes)
        boxes.insert(index, extra)
    return boxes


def parse_document(pdf_path, root, document_id, pages, *, report=lambda *args: None):
    ir = DocumentIR(document=DocumentMeta(id=document_id, source_pdf=Path(pdf_path).name,
        parser={"name": "pymupdf-layout", "version": pymupdf.VersionBind,
                "auto_parser_version": PARSER_VERSION,
                "settings": {"ocr_mode": "auto", "pages": pages}},
        created_at=time.strftime("%Y-%m-%dT%H:%M:%S")))
    warnings, difficult, rotations = [], [], {}
    audit_pages = {}
    expected_lines = {}
    preview_pages = []
    ir.document.parser["coordinate_audit"] = {"version": 1, "pages": audit_pages,
                                               "preview_pages": preview_pages}
    with pymupdf.open(pdf_path) as document:
        from app.parsing.line_numbers import remove_line_numbers
        from app.parsing.reading_flow import reconstruct, vocabulary
        # Filter before both layout inference and omitted-line recovery. Doing
        # this after translation cannot repair the polluted paragraph boundaries.
        filtered = remove_line_numbers(document, pages)
        margins = running_margins(document, pages)
        ir.document.parser["line_number_filter"] = {"version": 1, "pages": filtered,
                                                    "removed": sum(filtered.values())}
        lexicon = vocabulary('\n'.join(document[n-1].get_text() for n in pages))
        ir.document.page_count = len(document)
        for number in pages:
            report("layout_analysis", number, f"自动解析第 {number}/{len(document)} 页：文字与版面")
            page = document[number - 1]
            rotation = page.rotation
            width, height = page.rect.width, page.rect.height
            rotations[number] = rotation
            # Analyze the original text coordinate system; map anchors back to
            # the displayed PDF orientation after parsing. Never save this edit.
            if rotation:
                page.set_rotation(0)
            native = page.get_text()
            chars = len(native.strip())
            image_area = sum((pymupdf.Rect(i["bbox"]) & page.rect).get_area() for i in page.get_image_info())
            scan = image_area > page.rect.get_area() * .5 and chars < 100
            if (chars and not readable_text(native)) or scan or (not chars and (page.get_images() or page.get_drawings())):
                difficult.append(number)
                preview_pages.append(number)
                blocks = [_preview(page, root, "此页没有可靠文字层，已保留原页；本版本不识别图片中的文字。")]
            else:
                try:
                    data = json.loads(document.to_json(pages=[number - 1], use_ocr=False))
                    boxes = expand_front_matter_cells(data["pages"][0]["boxes"])
                    margin = margins.get(number) or []
                    boxes = exclude_running_text(page, boxes, margin)
                    boxes, missing, counts = assign_lines(page, boxes, margin)
                    audit_pages[str(number)] = counts
                    boxes = _insert_missing(boxes, missing)
                    expected_lines[number] = {line.id for b in boxes if b.get('boxclass') not in _SKIP
                                              for line in b['source_lines']}
                    boxes = [b for b in boxes if b.get("boxclass") != "footnote"] + [b for b in boxes if b.get("boxclass") == "footnote"]
                    formulas = page_formulas(page)
                    blocks = [b for i, box in enumerate(boxes)
                              for b in _blocks_for_box(page, box, root, i, lexicon, formulas)]
                    blocks = group_figure_panels(page, blocks, root, _crop)
                    if any(b.type is BlockType.FIGURE and b.quality.needs_review for b in blocks):
                        difficult.append(number)
                    if chars and not blocks:
                        raise ValueError("未提取到正文区域")
                    if missing:
                        warnings.append(f"第 {number} 页补回 {len(missing)} 行未归类文字，请核对局部顺序。")
                except Exception as error:
                    # Keep the source visible and make the incomplete parse explicit.
                    blocks = [_preview(page, root, "此页版面分析未完成，已保留原页，请对照 PDF 阅读。")]
                    difficult.append(number)
                    preview_pages.append(number)
                    audit_pages.pop(str(number), None)
                    expected_lines.pop(number, None)
                    warnings.append(f"第 {number} 页版面分析异常：{type(error).__name__}")
            ir.pages.append(PageInfo(number=number, width=width, height=height,
                                     rotation=rotation, strategy="native",
                                     reading_order_method="pymupdf-layout"))
            ir.blocks.extend(blocks)
        if difficult:
            warnings.append("以下页面含无法提取的内容，已保留原页或区域图像：" + "、".join(map(str, difficult)))
        ir.blocks = reconstruct(ir.blocks, lexicon)
    saved_lines = defaultdict(Counter)
    for block in ir.blocks:
        for region in block.source.regions:
            saved_lines[region['page']].update(line['id'] for line in region.get('lines', ()))
    for number, expected in expected_lines.items():
        counts = saved_lines[number]
        missing_ids = sorted(expected - counts.keys())
        duplicated_ids = sorted(k for k, v in counts.items() if v > 1)
        audit_pages[str(number)].update(retained=len(counts), missing_ids=missing_ids, duplicate_ids=duplicated_ids)
        if missing_ids or duplicated_ids:
            warnings.append(f"第 {number} 页原文行核验发现 {len(missing_ids)} 处遗漏、"
                            f"{len(duplicated_ids)} 处重复，请对照 PDF 核对。")
    def rotate(box, rotation):
        if not rotation:
            return box
        points = [(x, y) for x in (box[0], box[2]) for y in (box[1], box[3])]
        transformed = [(1-y, x) if rotation == 90 else (1-x, 1-y) if rotation == 180 else (y, 1-x) for x, y in points]
        return [min(x for x,y in transformed), min(y for x,y in transformed), max(x for x,y in transformed), max(y for x,y in transformed)]
    for block in ir.blocks:
        block.bbox = rotate(block.bbox, rotations.get(block.page, 0))
        for region in [*block.source.regions, *block.content.inline_math]:
            region["bbox"] = rotate(region["bbox"], rotations.get(region['page'], 0))
            for line in region.get('lines', ()):
                line['bbox'] = rotate(line['bbox'], rotations.get(region['page'], 0))
    # First-page title detection is based on the layout heading and its font size,
    # not a publisher template. Existing document titles always take precedence.
    if not any(b.type is BlockType.DOCUMENT_TITLE for b in ir.blocks):
        first = next((b for b in ir.blocks if b.page == 1 and b.type is BlockType.HEADING), None)
        if first and not re.match(r"^(abstract|摘要|\d+[.\s])", first.content.text or "", re.I):
            first.type, first.heading_level = BlockType.DOCUMENT_TITLE, None
    title = next((b.content.text for b in ir.blocks if b.type is BlockType.DOCUMENT_TITLE), None)
    ir.document.title = title or Path(pdf_path).stem
    return ir, warnings
