"""Read a PDF line once, assigning it to a single layout region.

get_textbox() returns intersecting glyphs, even from a neighbouring line.
Conversely, layout JSON can omit the spaces between styled fragments. Use
the layout for block boundaries and the original text spans for their text.
"""
from __future__ import annotations

import re
from collections import Counter
from statistics import median

import pymupdf

from app.parsing.page_strategy import LayoutBox, resolve_reading_order

_DIGITS = "0123456789+-−()"
_SUPER = str.maketrans(_DIGITS, "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁻⁽⁾")
_SUB = str.maketrans(_DIGITS, "₀₁₂₃₄₅₆₇₈₉₊₋₋₍₎")
_SCRIPT = re.compile(r"(?=.*[0-9])[0-9−+(),–\-]+")
_CID = pymupdf.TEXT_USE_CID_FOR_UNKNOWN_UNICODE
_FLAGS = pymupdf.TEXTFLAGS_DICT & ~(pymupdf.TEXT_PRESERVE_IMAGES | pymupdf.TEXT_PRESERVE_LIGATURES | _CID)
_MATH_GLYPHS = {"Delta1": "Δ", "Delta": "Δ", "Omega": "Ω", "mu": "μ", "pi": "π",
                "partialdiff": "∂", "minus": "−", "multiply": "×", "plusminus": "±",
                "summation": "∑", "integral": "∫", "product": "∏", "infinity": "∞",
                "lessequal": "≤", "greaterequal": "≥", "notequal": "≠", "radical": "√",
                "parenleft": "(", "parenright": ")", "bracketleft": "[", "bracketright": "]"}


def _encoding_differences(array):
    """PDF simple fonts can name their symbols even without a ToUnicode map."""
    code = None
    result = {}
    for token in re.findall(r"/[^\s/\[\]]+|\d+", array):
        if token[0] != "/":
            code = int(token) if len(token) <= 3 else None
            continue
        if code is not None and code <= 255:
            name = re.sub(r"(?:[Bb]igg?|display|text)$", "", token[1:])
            if name in _MATH_GLYPHS:
                result[code] = _MATH_GLYPHS[name]
            code += 1
    return result


def _native_dict(page):
    def spans(data):
        for b in data["blocks"]:
            for line in b.get("lines", []):
                yield from line["spans"]
    data = page.get_text("dict", flags=_FLAGS)
    unknown = [span for span in spans(data) if "\ufffd" in span["text"]]
    if not unknown:
        return data
    # Never let a missing glyph become its numeric PDF code (e.g. Δ -> "1").
    # Require both an explicit glyph name and a matching font, origin and run.
    maps = {}
    for xref, _, kind, base, *_ in page.get_fonts():
        if not xref or kind not in {"Type1", "TrueType"}:
            continue
        font = re.sub(r"^[A-Z]{6}\+", "", base)
        _, array = page.parent.xref_get_key(xref, "Encoding/Differences")
        mapping = _encoding_differences(array)
        maps[font] = mapping if maps.get(font, mapping) == mapping else {}
    if any(maps.values()):
        keyed = {(s["font"], tuple(s["origin"])): s["text"]
                 for s in spans(page.get_text("dict", flags=_FLAGS | _CID))}
        for span in unknown:
            raw = keyed.get((span["font"], tuple(span["origin"])), "")
            mapping = maps.get(span["font"], {})
            if len(raw) == len(span["text"]) and mapping:
                span["text"] = "".join(mapping.get(ord(c), t) if t == "\ufffd" else t
                                       for c, t in zip(raw, span["text"]))
    return data


def _line_text(line):
    spans = line["spans"]
    if len(spans) < 2 or line.get("dir", (1, 0))[0] < .95:
        return "".join(s["text"] for s in spans)
    # Use the prevailing prose baseline, not the biggest glyph (drop cap).
    main = max(spans, key=lambda s: len(s["text"].strip()) * s["size"])
    size = main["size"]
    parts = []
    for s in spans:
        value = s["text"]
        if size > 0 and .38 * size <= s["size"] < .86 * size and _SCRIPT.fullmatch(value.strip()):
            offset = (s["origin"][1] - main["origin"][1]) / size
            if .10 <= abs(offset) <= .62:
                value = value.translate(_SUPER if offset < 0 else _SUB)
        parts.append(value)
    return "".join(parts)


def _microprint(rect, line, height):
    # Invisible production metadata in a few points at the extreme page edge.
    return (rect.y1 < height * .04 or rect.y0 > height * .965) and all(
        s["size"] < 3 for s in line["spans"])


def diagonal_overlay(line, page_rect):
    # A faint page-wide diagonal watermark can intersect both columns.
    # Keep vertical writing, rotated plot labels and opaque titles.
    dx, dy = line.get("dir", (1, 0))
    rect = pymupdf.Rect(line["bbox"]) & page_rect
    return (.28 < abs(dx) < .95 and abs(dy) > .3 and bool(line["spans"])
            and rect.width > .2 * page_rect.width and rect.height > .15 * page_rect.height
            and all(s.get("alpha", 255) <= 64 and s["size"] > .04 * page_rect.height
                    for s in line["spans"]))


def _deduplicated_lines(page, data=None):
    seen = set()
    for block in (data or _native_dict(page))["blocks"]:
        group = []
        for line in block.get("lines", []):
            rect = pymupdf.Rect(line["bbox"]) & page.rect
            if rect.is_empty or not line["spans"] or _microprint(rect, line, page.rect.height):
                continue
            if diagonal_overlay(line, page.rect):
                continue
            text = _line_text(line).strip()
            key = (tuple(round(v, 1) for v in rect), text)
            if not text or key in seen:
                continue
            seen.add(key)
            group.append((rect, text, line))
        if group:
            yield group


def _line_order(rows):
    # Most text blocks contain just one column. Use physical row order even
    # when the PDF stores a word or a superscript in a later text operation.
    if not rows or any(row[2].get("dir", (1, 0))[0] < .95 for row in rows):
        return rows
    def baseline(row):
        return min(s["origin"][1] for s in row[2]["spans"] if s["text"].strip())
    ordered = []
    band = []
    for row in sorted(rows, key=baseline):
        if band and baseline(row) - baseline(band[0]) > min(2.5, band[0][0].height * .25):
            ordered.extend(sorted(band, key=lambda r: r[0].x0))
            band = []
        band.append(row)
    ordered.extend(sorted(band, key=lambda r: r[0].x0))
    return ordered


def _joined(rows):
    rows = _line_order(rows)
    if not rows:
        return ""
    lines = [row[1] for row in rows]
    # A large initial letter can have a baseline two or three rows lower than
    # the first line of the paragraph. Only reattach an isolated leading cap.
    if len(rows) > 1:
        normal = median(row[0].height for row in rows)
        for i, (r, t, _) in enumerate(rows[:4]):
            if (len(t) == 1 and t.isupper() and r.height > 1.55 * normal
                    and r.y0 < rows[0][0].y1 and r.x1 <= rows[1 if i == 0 else 0][0].x0 + 1):
                rest = lines[1 if i == 0 else 0]
                if rest and rest[0].islower():
                    lines.pop(i)
                    lines[0] = t + rest
                break
    return "\n".join(lines)


def assign_lines(page, boxes, data=None):
    """Populate temporary extraction data and return genuinely unassigned lines."""
    from app.parsing.algorithm_regions import code_lines, place_regions, ruled_regions
    from app.parsing.code_regions import source_regions
    lines = list(_deduplicated_lines(page, data))
    all_rows = [row for group in lines for row in group]
    ruled = ruled_regions(page, all_rows)
    place_regions(boxes, ruled)
    listings = {}
    for rect, text in source_regions(all_rows):
        if any(rect.intersects(r) for r in ruled):
            continue
        # Do not consume part of a neighbouring table or its caption.
        if any(b.get("boxclass") == "table" and rect.intersects(
                pymupdf.Rect(*(b[k] for k in ("x0","y0","x1","y1")))) for b in boxes):
            continue
        region = (rect + (-2, -1, 2, 1)) & page.rect
        listings[tuple(region)] = text
        place_regions(boxes, [region], "code")
    regions = [pymupdf.Rect(b["x0"], b["y0"], b["x1"], b["y1"]) & page.rect for b in boxes]
    groups = [[] for _ in boxes]
    missing = []
    for raw in lines:
        for line in raw:
            rect, text, _ = line
            x, y = (rect.x0 + rect.x1) / 2, (rect.y0 + rect.y1) / 2
            nearby = [i for i, r in enumerate(regions) if r.x0 <= x <= r.x1 and r.y0 <= y <= r.y1]
            if not nearby:
                if len(text) > 1:
                    missing.append({"x0": rect.x0, "y0": rect.y0, "x1": rect.x1,
                                    "y1": rect.y1, "boxclass": "text", "_native": text,
                                    "_recovered": True})
                continue
            idx = min(nearby, key=lambda i: (boxes[i].get("boxclass") not in ("algorithm", "code"),
                                              -(regions[i] & rect).get_area(), regions[i].get_area()))
            groups[idx].append(line)
    for box, rows, region in zip(boxes, groups, regions):
        if rows:
            if len(rows) <= 2:
                box["_short_lines"] = [(rect, text) for rect, text, _ in rows]
            if box.get("boxclass") == "code" and tuple(region) in listings:
                box["_native"] = listings[tuple(region)]
            else:
                box["_native"] = (code_lines(_line_order(rows)) if box.get("boxclass") in ("algorithm", "code")
                                  else _joined(rows))
            weights = Counter()
            for _, _, line in rows:
                for span in line["spans"]:
                    weights[bool(span["flags"] & 16)] += len(span["text"].strip())
            box["_bold"] = weights[True] > .8 * sum(weights.values())
    return missing


def fallback_boxes(page):
    """Retain usable text and anchors after a page-local layout failure."""
    width, height = page.rect.width, page.rect.height
    candidates = []
    for rows in _deduplicated_lines(page):
        rect = pymupdf.Rect(rows[0][0])
        for other, _, _ in rows[1:]:
            rect |= other
        candidates.append(LayoutBox("text", [rect.x0 / width, rect.y0 / height,
                                             rect.x1 / width, rect.y1 / height],
                                    text=_joined(rows), extra=dict(zip(("x0", "y0", "x1", "y1"), rect))))
    ordered, _ = resolve_reading_order(candidates, mode="legacy-geometric")
    return [{**box.extra, "boxclass": "text", "_native": box.text} for box in ordered]
