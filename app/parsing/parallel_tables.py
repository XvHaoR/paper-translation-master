"""Separate two parallel tables only when PDF rules and cell evidence agree.

A model can emit one HTML grid across two columns. Captions alone are not
permission to guess which values belong to which table. Never change a value,
split a merged cell or infer missing rows.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from copy import deepcopy
import re
import unicodedata
import xml.etree.ElementTree as ET

import pymupdf as fitz

from app.models.ir import BlockContent, BlockType as T
from app.parsing.reading_flow import CAPTION
from app.rendering.markdown_util import clean_table_html


def _tokens(text):
    normalized = unicodedata.normalize("NFKC", text)
    return Counter(re.findall(r"\d+(?:[.,]\d+)*|[^\s\d]", normalized))


def _rectangles(page, table, captions):
    w, h = page.rect.width, page.rect.height
    x, top, right, bottom = table.bbox
    bounds = fitz.Rect(x*w, top*h, right*w, bottom*h)
    if bounds.width < w*.4 or bounds.height < 20:
        return None
    # Require a top and bottom rule for each independent box. A pair of
    # spanning lines around a single table is not sufficient.
    rules = [fitz.Rect(p["rect"]) for p in page.get_cdrawings() if p.get("rect")]
    rules = [r for r in rules if r.height <= 2 and r.x0 >= bounds.x0-6 and r.x1 <= bounds.x1+6
             and .20*bounds.width < r.width < .80*bounds.width]
    starts = [r for r in rules if abs(r.y0-bounds.y0) <= 5]
    ends = [r for r in rules if abs(r.y1-bounds.y1) <= 5]
    if not len(starts) == len(ends) == 2:
        return None
    boxes = []
    for first,last in zip(sorted(starts,key=lambda r:r.x0), sorted(ends,key=lambda r:r.x0)):
        if abs(first.x0-last.x0) > 2 or abs(first.x1-last.x1) > 2:
            return None
        r = fitz.Rect(first.x0, first.y0, last.x1, last.y1) & page.rect
        center = sum(captions[len(boxes)].bbox[::2])*w/2
        if abs(center - (r.x0+r.x1)/2) > r.width*.28:
            return None
        boxes.append(r)
    a, b = boxes
    if (abs(a.x0-bounds.x0)>6 or abs(b.x1-bounds.x1)>6 or a.x1-b.x0>min(a.width,b.width)*.08
            or b.x0-a.x1>bounds.width*.18):
        return None
    return boxes


def _printed(page, boxes):
    evidence = [Counter(), Counter()]
    middle = (boxes[0].x1+boxes[1].x0)/2
    for part in page.get_text("dict", flags=0)["blocks"]:
        for line in part.get("lines", []):
            for span in line.get("spans", []):
                if not span.get("alpha",255) or not span.get("char_flags",16) & 24:
                    continue
                a,y,b,end = span["bbox"]
                x = (a+b)/2
                index = int(x>middle)
                if fitz.Point(x,(y+end)/2) in boxes[index]:
                    evidence[index].update(_tokens(span["text"]))
    return evidence


def _grid(root):
    # Record logical column extents, accounting for spans on earlier rows.
    width = None
    active = {}
    positions = []
    rows = list(root.iter("tr"))
    if not 2 <= len(rows) <= 600:
        return None
    for i, row in enumerate(rows):
        taken = {j for j, end in active.items() if end > i}
        x = 0
        for cell in row:
            if cell.tag not in {"td", "th"}:
                return None
            while x in taken:
                x += 1
            stop = x + int(cell.get("colspan","1"))
            end = i + int(cell.get("rowspan","1"))
            if not x < stop <= 150 or not i < end <= len(rows) or taken.intersection(range(x,stop)):
                return None
            positions.append((row,cell,x,stop))
            for j in range(x, stop):
                taken.add(j)
                active[j] = end
            x = stop
        width = width or len(taken)
        if taken != set(range(width)):
            return None
    return width,positions


def _split_html(html,evidence):
    if not html or len(html)>300000 or not all(any(s.isnumeric() for s in e) for e in evidence):
        return None
    root = ET.fromstring(clean_table_html(html))
    if (root.tag != "table" or len(list(root.iter("table"))) != 1 or root.find(".//caption") is not None
            or any((e.text or "").strip() or any((child.tail or "").strip() for child in e)
                   for e in root.iter() if e.tag in {"table","thead","tbody","tfoot","tr"})):
        return None
    grid = _grid(root)
    if not grid:
        return None
    width, cells = grid
    counts = [Counter() for _ in range(width)]
    blocked = set()
    for _,cell,start,end in cells:
        counts[start].update(_tokens("".join(cell.itertext())))
        blocked.update(range(start+1,end))
    left, right, choices = Counter(), sum(counts,Counter()), []
    for cut in range(1,width):
        left.update(counts[cut-1])
        right.subtract(counts[cut-1])
        if cut in blocked or min(cut,width-cut)<2:
            continue
        if left == evidence[0] and right == evidence[1]:
            choices.append(cut)
    if len(choices) != 1:
        return None
    cut, = choices
    right_root = deepcopy(root)
    right_cells = _grid(right_root)[1]
    for (row,cell,start,_),(other,duplicate,_,_) in zip(cells,right_cells):
        if start<cut:
            other.remove(duplicate)
        else:
            row.remove(cell)
    return [BlockContent(
        html=ET.tostring(node,encoding="unicode",short_empty_elements=False),
        rows=len(list(node.iter("tr"))),cols=n,note="已按 PDF 边线、表注和单元格内容分开并排表格")
        for node,n in ((root,cut),(right_root,width-cut))]


def _pair(captions):
    if len(captions) != 2 or any(c.placement == "manual" or len(c.bbox)!=4 for c in captions):
        return False
    a,b = captions
    if abs(a.bbox[1]-b.bbox[1]) > .018 or a.bbox[2]>b.bbox[0]+.01:
        return False
    labels = [CAPTION.match(c.content.text or "") for c in captions]
    if any(not m or m["kind"].casefold() not in {"table","表"} for m in labels):
        return False
    numbers = [re.search(r"\d+", m[0]) for m in labels]
    return all(numbers) and numbers[0][0] != numbers[1][0]


def recover_parallel_tables(blocks, document):
    ids = {b.id for b in blocks}
    owners = defaultdict(list)
    for b in blocks:
        if b.type is T.CAPTION and b.anchor_id:
            owners[b.anchor_id].append(b)
    result = []
    for table in blocks:
        result.append(table)
        if (table.type is not T.TABLE or table.placement == "manual" or len(table.bbox)!=4
                or len(table.source.regions)>1 or table.id+"-right" in ids):
            continue
        captions = owners[table.id]
        if not _pair(captions) or any(c.page!=table.page for c in captions):
            continue
        pieces = None
        try:
            if document is not None and 1<=table.page<=len(document):
                page = document[table.page-1]
                boxes = None if page.rotation else _rectangles(page,table,captions)
                if boxes:
                    pieces = _split_html(table.content.html, _printed(page,boxes))
        except (ArithmeticError, RuntimeError, ValueError, KeyError, TypeError, ET.ParseError):
            pass
        if not pieces:
            warning = "可能有两张并排表格，无法核实分界，请对照原图。"
            table.quality.needs_review = True
            if warning not in table.quality.warnings:
                table.quality.warnings.append(warning)
            continue
        right = table.model_copy(deep=True)
        right.id += "-right"
        result.append(right)
        ids.add(right.id)
        for b,cap,box,part in zip((table,right),captions,boxes,pieces):
            b.layout_label = "verified_split_table"
            b.content = part
            b.source.regions = []
            b.source.text = None
            w,h = page.rect.width,page.rect.height
            b.bbox = [box.x0/w, box.y0/h, box.x1/w, box.y1/h]
            cap.anchor_id = b.id
    return result
