"""Recover side-by-side algorithms misidentified as a single data table.

A table headed "Algorithm 1 / Algorithm 2" could equally be experimental
results. Require numbered program control flow in *every* column. Only
separate the PDF anchors if we can verify the actual printed boundaries.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET

import pymupdf as fitz

from app.models.ir import BlockContent, BlockType as T
from app.parsing.algorithm_regions import ruled_regions
from app.parsing.pseudocode import has_statements, is_title
from app.rendering.markdown_util import clean_table_html

_LINE = re.compile(r"^(\d{1,3})[:：]\s*(\S.*)$", re.S)
_BEGIN = re.compile(r"^(?:repeat\b|(?:for|while|if)\b.*\b(?:do|then)\b|如果|对于|對於)", re.I)
_END = re.compile(r"^(?:end(?:for|while|if)?\b|until\b|结束|結束)", re.I)
_WARNING = "并排伪代码共用一个定位框，请对照原图核对分栏。"


def _column(cells):
    if not is_title(cells[0]):
        return None
    steps, lines = [], [cells[0]]
    for cell in cells[1:]:
        if not cell:
            continue
        match = _LINE.match(cell)
        if match and int(match[1]) == len(steps) + 1:
            steps.append(match[2])
            lines.append(cell)
        elif steps and re.fullmatch(r"\$[^$]+\$[.,]?", cell):
            # A display equation continuing the preceding instruction.
            lines.append(cell)
        else:
            return None
    if (len(steps) < 3 or not any(_BEGIN.match(s) for s in steps) or not any(_END.match(s) for s in steps)
            or not has_statements("\n".join(lines))):
        return None
    return lines


def _title_id(line):
    return re.search(r"\d+", line)[0]


def _programs(html):
    if not html or len(html) > 160000 or not re.search(r"algor|pseudo|算法|偽代碼|伪代码|アルゴリズム", html[:500], re.I):
        return []
    try:
        table = ET.fromstring(clean_table_html(html))
    except (ET.ParseError, ValueError):
        return []
    if table.tag != "table" or any(n.tag not in {
        "table", "thead", "tbody", "tr", "td", "th", "strong", "b", "em", "i", "span", "code"
    } or n.attrib for n in table.iter()) or list(table.iter("table")) != [table]:
        return []
    rows = [["".join(cell.itertext()).strip() for cell in tr] for tr in table.iter("tr")]
    if not rows or not 1 <= len(rows[0]) <= 4 or not 4 <= len(rows) <= 300:
        return []
    if any(len(r) != len(rows[0]) for r in rows):
        return []
    columns = [_column(col) for col in zip(*rows)]
    if not all(columns) or len({_title_id(col[0]) for col in columns}) != len(columns):
        return []
    return columns


def _printed_regions(page, bbox, columns):
    if not page or page.rotation or len(bbox) != 4:
        return []
    from app.parsing.native_lines import _deduplicated_lines
    from app.parsing.ocr_gaps import _visible

    w, h = page.rect.width, page.rect.height
    bounds = fitz.Rect(bbox[0]*w, bbox[1]*h, bbox[2]*w, bbox[3]*h)
    if not bounds.get_area():
        return []
    rows = [line for group in _deduplicated_lines(page) for line in group
            if _visible(line[2]) and bounds.intersects(line[0])]
    regions = sorted((r for r in ruled_regions(page, rows)
                      if (r & bounds).get_area() >= .90 * r.get_area()), key=lambda r: r.x0)
    if (len(regions) != len(columns) or sum(r.get_area() for r in regions) < .75 * bounds.get_area()
            or any(a.x1 > b.x0 or abs(a.y0 - b.y0) > 10 for a, b in zip(regions, regions[1:]))):
        return []
    for region, column in zip(regions, columns):
        headings = [s for r,s,_ in rows if region.intersects(r) and is_title(s) and region.x0-2 <= r.x0 < region.x1]
        if len(headings) != 1 or _title_id(headings[0]) != _title_id(column[0]):
            return []
    return regions


def _indent(lines, region, words):
    # Infer offsets only from printed numbered lines. Do not reconstruct
    # nesting from language keywords or invent line numbers.
    numbers = [_LINE.match(line) for line in lines]
    numbers = [m[1] for m in numbers if m]
    offsets = {}
    for n in numbers:
        starts = [a for a in words if a[4] in (n+":", n+"：") and region.x0-1 <= a[0] < region.x0+22
                  and region.y0 < a[1] < region.y1]
        if len(starts) != 1:
            return lines
        marker, = starts
        body = [a[0] for a in words if marker[2] <= a[0] < region.x1 and abs(a[1]-marker[1]) < 2]
        if not body:
            return lines
        offsets[n] = min(body)
    left = min(offsets.values())
    if max(offsets.values()) - left > 42:
        return lines
    result = []
    for line in lines:
        match = _LINE.match(line)
        if match:
            depth = round((offsets[match[1]]-left)/2.3)
            line = line[:match.end(1)+1] + " " * (1+depth) + match[2]
        result.append(line)
    return result


def recover_algorithm_tables(blocks, document):
    ids = {b.id for b in blocks}
    owners = {b.anchor_id for b in blocks if b.anchor_id}
    output = []
    for b in blocks:
        columns = (_programs(b.content.html) if b.type is T.TABLE and b.placement != "manual"
                   and b.id not in owners and len(b.source.regions) <= 1 else [])
        if not columns:
            output.append(b)
            continue
        page = document[b.page-1] if document is not None and 1 <= b.page <= len(document) else None
        keys = [b.id] + [f"{b.id}-algo-{i+1}" for i in range(1,len(columns))]
        regions = []
        try:
            if not ids.intersection(keys[1:]):
                regions = _printed_regions(page, b.bbox, columns)
                if regions:
                    words = page.get_text("words")
                    columns = [_indent(c, r, words) for c,r in zip(columns, regions)]
        except (RuntimeError, TypeError, IndexError, KeyError, ValueError, ArithmeticError):
            regions = []
        programs = ["\n".join(c) for c in columns]
        if not regions:
            programs = ["\n\n".join(programs)]
        for i, text in enumerate(programs):
            item = b.model_copy(deep=True)
            item.type = T.ALGORITHM
            item.layout_label = "algorithm_table"
            item.id = keys[i]
            ids.add(item.id)
            item.content = BlockContent(text=text)
            item.source.text = text
            item.source.regions = []
            if regions:
                r = regions[i]
                w,h = page.rect.width,page.rect.height
                item.bbox = [r.x0/w,r.y0/h,r.x1/w,r.y1/h]
            elif len(columns) > 1:
                item.quality.needs_review = True
                item.quality.warnings.append(_WARNING)
            output.append(item)
    return output
