"""Printed source listings. Use only visible glyphs, never execute a snippet.

An OCR result may read x[:,::-1] as x[:,-:1]. Prefer the embedded text if
the position, font, programming syntax and actual contents all agree.
"""
from collections import Counter
import re
from statistics import median

import pymupdf

from app.models.ir import BlockType as T


_SYNTAX = re.compile(
    r"^(?:from \w[\w.]* import |import \w|def \w+\(|class \w+[:(]|(?:for |if |while |elif |except\b|try:|else:).*:"
    r"|[A-Za-z_]\w*(?:\.\w+|\[[^]]+\]|\s*,\s*\w+)*\s*(?::=|=(?!=)|<-)\s*\S"
    r"|[A-Za-z_]\w*(?:\.\w+)+\(.*\)|(?:let|var|const|int|double|float) \w+\s*=)")


def _line(row):
    rect, _, line = row
    spans = [s for s in line["spans"] if s["text"].strip()]
    if (not spans or line.get("dir", (1., 0.))[0] < .99
            or not all(s["flags"] & 8 and s.get("alpha", 255) and s.get("char_flags", 16) & 24 for s in spans)):
        return None
    # Read the original span text. In particular, retain underscores, $, #,
    # literal spaces and escapes instead of treating them as math or Markdown.
    raw = "".join(s["text"] for s in line["spans"]).rstrip()
    if not raw or "\ufffd" in raw or any(ord(c) < 32 for c in raw):
        return None
    return rect, raw


def _listing(run):
    if len(run) < 3:
        return None
    text = [s.strip() for _, s in run]
    if sum(bool(_SYNTAX.match(s)) for s in text) < 2 or not any(
            s.startswith(("#", "//", "import ", "def ", "class ")) or "(" in s for s in text):
        return None
    advance = median(r.width / len(s) for r, s in run)
    if not 1.5 <= advance <= 18:
        return None
    left = min(r.x0 for r, _ in run)
    indent = [(r.x0 - left) / advance for r, _ in run]
    if any(x > 64 or abs(round(x)-x) > .38 for x in indent):
        return None
    rect = pymupdf.Rect(run[0][0])
    for r, _ in run[1:]:
        rect.include_rect(r)
    return rect, "\n".join(" " * round(n) + s for n, (_, s) in zip(indent, run))


def source_regions(rows):
    # A non-code line or a move to another column ends the candidate.
    # Reject overlapping lines rather than interleaving two columns.
    run = []
    for row in rows:
        line = _line(row)
        if run:
            prev = run[-1][0]
            if (line is None or not .62 * prev.height <= line[0].y0 - prev.y0 <= 2.15 * prev.height
                    or abs(line[0].x0 - prev.x0) > 16 * prev.height):
                listing = _listing(run)
                if listing:
                    yield listing
                run = []
        if line:
            run.append(line)
    listing = _listing(run)
    if listing:
        yield listing


def _agrees(a, b):
    # Linear cost even for repetitive OCR output. Include the start and end so
    # that a partial listing cannot replace a complete one.
    a, b = ("".join(s.split()) for s in (a, b))
    if min(len(a), len(b)) < 20 or abs(len(a)-len(b)) > max(len(a), len(b)) * .12:
        return False
    def grams(s):
        return Counter(zip(s, s[1:], s[2:]))
    return (a[:6] == b[:6] and a[-5:] == b[-5:] and
            (grams(a) & grams(b)).total() >= .82 * (max(len(a), len(b)) - 2))


def restore_source(page, rows, visible):
    candidates = [b for b in visible if b.type in (T.CODE, T.ALGORITHM)
                  and len(b.bbox) == 4 and b.placement != "manual"]
    if not candidates:
        return
    for rect, text in source_regions(rows):
        for block in candidates:
            x, y, right, end = block.bbox
            w, h = page.rect.width, page.rect.height
            region = pymupdf.Rect(x*w, y*h, right*w, end*h)
            overlap = (rect & region).get_area()
            if (overlap < .86 * rect.get_area() or overlap < .40 * region.get_area()
                    or not _agrees(text, block.content.text or "")):
                continue
            block.type = T.CODE
            block.content.native_text = block.content.text = text
            block.content.note = "已按原 PDF 等宽文字层核对代码"
            break
