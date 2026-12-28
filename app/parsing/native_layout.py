"""Layout-only handling of PDF artifacts and mislabelled short captions.

The text spans, evidence crops and exported assets always come from the
original page. Only block segmentation may use a temporary analysis page.
"""
from __future__ import annotations

import json
import re

import pymupdf

from app.parsing.native_lines import diagonal_overlay
from app.parsing.reading_flow import CAPTION


def _is_watermark_form(data: bytes) -> bool:
    # Only a standalone pagination artifact. Do not skip a whole page if one
    # form also contains real text, an illustration, or another marked region.
    if not data or len(data) > 4096:
        return False
    start, marker, body = data.partition(b"/Artifact")
    if not marker or not re.fullmatch(rb"[\s\d.+\-qQTLreWn*]*", start):
        return False
    attributes, begin, ops = body.partition(b"BDC")
    if not (begin and re.search(rb"/Subtype\s*/Watermark\b", attributes)
            and re.search(rb"/Type\s*/Pagination\b", attributes)):
        return False
    return (len(attributes) <= 240 and ops.count(b"EMC") == 1
            and re.fullmatch(rb"[\sQ]*", ops.split(b"EMC")[1]) is not None)


def _layout(document, index):
    return json.loads(document.to_json(pages=[index], use_ocr=False))["pages"][0]["boxes"]


def layout_boxes(page, data):
    if any(diagonal_overlay(line, page.rect) for block in data["blocks"]
           for line in block.get("lines", ())):
        try:
            with pymupdf.open() as scratch:
                scratch.insert_pdf(page.parent, from_page=page.number, to_page=page.number,
                                   links=False, annots=False)
                changed = False
                for ref, *_ in scratch[0].get_xobjects():
                    _, length = scratch.xref_get_key(ref, "Length")
                    if not length.isdigit() or not 0 < int(length) <= 4096:
                        continue
                    if _is_watermark_form(scratch.xref_stream(ref)):
                        scratch.update_stream(ref, b"q Q")
                        changed = True
                if changed:
                    boxes = _layout(scratch, 0)
                    if boxes:
                        return boxes
        except (AttributeError, IndexError, RuntimeError, ValueError, OSError, KeyError, TypeError):
            pass  # Optional correction must never force a page into fallback.
    return _layout(page.parent, page.number)


def _near_media(boxes, box, rect, kind):
    target = "table" if kind.casefold() in ("table", "表") else "picture"
    for candidate in boxes:
        if candidate is box or candidate.get("boxclass") != target:
            continue
        if candidate["y1"] - candidate["y0"] < 18:
            continue
        if max(rect.y0-candidate["y1"], candidate["y0"]-rect.y1, 0) > 28:
            continue
        if candidate["x0"] <= (rect.x0+rect.x1)/2 <= candidate["x1"]:
            return True
    return False


def refine_labels(page, boxes):
    output = []
    for box in boxes:
        label = box.get("boxclass")
        text = box.get("_native", "")
        if (label == "formula" and page.number == 0 and box["y1"] < .45*page.rect.height
                and len(text) >= 30 and re.search(r"@[\w.-]+\.[a-zA-Z]{2,}", text)):
            # Author and affiliation lists often include braces and asterisks.
            box["boxclass"] = "text"
        lines = sorted(box.pop("_short_lines", []), key=lambda item: item[0].x0)
        if (not lines or label not in {"text", "caption", "table", "picture", "section-header"}
                or box["y1"] - box["y0"] > 28
                or label == "table" and (box.get("table") or {}).get("col_count", 0) != 1):
            output.append(box)
            continue
        matches = [CAPTION.match(t) for _, t in lines]
        if (not all(matches) or any(not _near_media(boxes, box, line[0], match["kind"])
                                    for line, match in zip(lines, matches))):
            output.append(box)
            continue
        if len(lines) == 2:
            left, right = (item[0] for item in lines)
            if (abs(left.y0-right.y0) > 5 or left.x1 >= right.x0
                    or matches[0]["kind"].casefold() != matches[1]["kind"].casefold()
                    or re.findall(r"\d+", matches[0][0]) == re.findall(r"\d+", matches[1][0])):
                output.append(box)
                continue
        for rect, value in lines:
            output.append(dict(x0=rect.x0, x1=rect.x1, y0=rect.y0, y1=rect.y1,
                               boxclass="caption", _native=value))
    return output
