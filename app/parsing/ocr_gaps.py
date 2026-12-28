"""Small OCR omissions that can be corroborated by visible, positioned PDF text.

Never reconstruct missing math or overwrite a user's edits. Degenerate scans,
rotated pages and ambiguous overlapping regions are left to the OCR engine.
"""
from __future__ import annotations

from collections import defaultdict
import logging
import re

import pymupdf as fitz

from app.models.ir import Block, BlockContent, BlockType as T, QualityInfo, SourceInfo, SourceMethod
from app.parsing.algorithm_regions import code_lines, ruled_regions
from app.parsing.code_regions import restore_source
from app.parsing.math_conditions import verify_conditions
from app.parsing.native_lines import _deduplicated_lines
from app.parsing.pseudocode import has_statements, is_title

logger = logging.getLogger(__name__)
_HIDDEN = {T.UNKNOWN, T.PAGE_HEADER, T.PAGE_FOOTER, T.PAGE_NUMBER}


def _plain(value):
    return "".join(char.casefold() for char in value if char.isalnum())


def _visible(line):
    return line.get("dir", (1., 0.))[0] > .98 and all(
        s.get("alpha", 255) and (s.get("char_flags", 16) & 24)
        for s in line["spans"] if s["text"].strip())


def _gaps(formulas):
    # Require two *adjacent*, same-column displays with just enough space for
    # one to three printed prose lines, and no intervening occupied blocks.
    for above, below in zip(formulas, formulas[1:]):
        if above.type != T.EQUATION_BLOCK or below.type != T.EQUATION_BLOCK:
            continue
        a, b = above.bbox, below.bbox
        if len(a) != 4 or len(b) != 4 or not .008 <= b[1]-a[3] <= .071:
            continue
        if min(a[2], b[2]) <= max(a[0], b[0]):
            continue
        yield above, below


def _add_prose(page, rows, visible, covered, existing):
    width, height = page.rect.width, page.rect.height
    additions = {}
    for above, below in _gaps(visible):
        a, b = above.bbox, below.bbox
        start, end = a[3]*height, b[1]*height
        mid = (max(a[0], b[0])+min(a[2], b[2])) * width / 2
        lines = []
        for r, text, line in rows:
            if not start < (r.y0+r.y1)/2 < end or not r.x0 - .08*width <= mid <= r.x1 + .08*width:
                continue
            if any(box.contains((r.tl + r.br) * .5) for box in covered):
                continue
            # Incomplete formula fragments and mixed-font math require a
            # human check. Only a whole, clean line is safe to insert.
            if (r.y0 < start - 1.8 or r.y1 > end + 1.8 or "\ufffd" in text
                    or r.width < width * .12 or not 4 <= r.height <= 25
                    or not re.fullmatch(r"[\w ,.，。；、（）():;’'—–\-]+",text)
                    or not (len(re.findall(r"[^\W\d_]{2,}",text)) >= 4 or
                            len(re.findall(r"[\u3400-\u9fff]",text)) >= 10)
                    or any(s["flags"] & 1 for s in line["spans"])):
                lines = []
                break
            lines.append((r,text))
        if not 1 <= len(lines) <= 3:
            continue
        lines.sort(key=lambda pair: pair[0].y0)
        if any(p[0].y1 > q[0].y0 + 2 for p,q in zip(lines,lines[1:])):
            continue
        text = " ".join(s for _,s in lines)
        if any(_plain(s) in existing for _,s in lines):
            continue
        r = fitz.Rect(lines[0][0])
        for rect, _ in lines[1:]:
            r.include_rect(rect)
        bbox = [r.x0/width,r.y0/height,r.x1/width,r.y1/height]
        additions[below.id] = Block(
            id=f"{above.id}-gap", type=T.PARAGRAPH, page=above.page, bbox=bbox, layout_label="native_formula_gap",
            content=BlockContent(text=text, native_text=text, note="由 PDF 文字层补回公式间漏行"),
            source=SourceInfo(method=SourceMethod.NATIVE, page=above.page, text=text))
    return additions


def _add_programs(page, rows, visible, covered, existing):
    if not any(is_title(s) for _,s,_ in rows):
        return []
    programs = []
    for idx, r in enumerate(ruled_regions(page,rows)):
        if any((box & r).get_area() > .12*min(r.get_area(),box.get_area()) for box in covered):
            continue  # never replace a table, prose or a legitimate figure
        inside = [(rect,s,line) for rect,s,line in rows
                  if r.x0-2 <= rect.x0 < r.x1 and r.y0 < (rect.y0+rect.y1)/2 < r.y1]
        titles = [s for _,s,_ in inside if is_title(s)]
        if len(titles) != 1 or _plain(titles[0]) in existing:
            continue
        text = code_lines(inside)
        if not has_statements(text):
            continue
        w,h = page.rect.width, page.rect.height
        bbox = [r.x0/w,r.y0/h,r.x1/w,r.y1/h]
        number = page.number+1
        program = Block(
            id=f"p{number:03}-native-algorithm-{idx}",type=T.ALGORITHM,page=number,
            layout_label="native_algorithm",bbox=bbox,
            content=BlockContent(text=text, native_text=text),
            source=SourceInfo(method=SourceMethod.NATIVE,page=number,text=text),
            quality=QualityInfo(needs_review=True,warnings=["由 PDF 文字层补回伪代码，请对照原图核对公式和缩进。"]))
        # Insert next to the closest block in this column, not in a parallel column.
        same = [b for b in visible if len(b.bbox)==4 and min(b.bbox[2],bbox[2])-max(b.bbox[0],bbox[0])>.08]
        below = min((b for b in same if b.bbox[1]>=bbox[3]-.005),key=lambda b:b.bbox[1],default=None)
        programs.append((below.id if below else None,program))
    return programs


def recover_ocr_gaps(blocks, document, pages):
    if document is None:
        return blocks
    sizes = {p["number"]:(p.get("width"),p.get("height")) for p in pages if isinstance(p,dict) and "number" in p}
    groups = defaultdict(list)
    covered = defaultdict(list)
    for block in blocks:
        groups[block.page].append(block)
        if block.type not in _HIDDEN:
            covered[block.page].append(block.bbox)
            for part in block.source.regions:
                if isinstance(part,dict):
                    covered[part.get("page")].append(part.get("bbox") or [])
    output = []
    for number, group in groups.items():
        width, height = sizes.get(number, (None,None))
        if not width or not height or not 1 <= number <= len(document):
            output.extend(group)
            continue
        page = document[number-1]
        if page.rotation or page.rect.is_empty or abs(width/height*page.rect.height/page.rect.width-1) >= .03:
            output.extend(group)
            continue
        visible = [b for b in group if b.type not in _HIDDEN]
        try:
            rows = [row for g in _deduplicated_lines(page) for row in g if _visible(row[2])]
            if not rows:
                output.extend(group)
                continue
            restore_source(page, rows, visible)
            verify_conditions(page, rows, visible)
            boxes = [fitz.Rect(x*page.rect.width,y*page.rect.height,right*page.rect.width,end*page.rect.height)
                     for x,y,right,end in (box for box in covered[number] if len(box)==4)]
            existing = _plain(" ".join(b.content.text or b.content.latex or "" for b in visible))
            prose = _add_prose(page,rows,visible,boxes,existing)
            programs = _add_programs(page,rows,visible,boxes,existing)
        except (RuntimeError, ValueError, IndexError, KeyError, TypeError, ArithmeticError):
            logger.debug("PDF page %s has no reliable gap evidence",number,exc_info=True)
            output.extend(group)
            continue
        for block in group:
            output.extend(program for anchor,program in programs if anchor == block.id)
            if block.id in prose:
                output.append(prose[block.id])
            output.append(block)
        output.extend(program for anchor,program in programs if anchor is None)
    return output
