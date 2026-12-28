"""Attach printed equation labels using baseline agreement, never inferred numbering."""
from __future__ import annotations

from collections import Counter, defaultdict
import re
import unicodedata

from app.models.ir import Block, BlockType

LABEL = re.compile(r"[A-Za-z]?\d{1,4}(?:\.\d{1,3}){0,2}[A-Za-z]?")


def _native_labels(page):
    # PDF coordinates differ from the OCR canvas on rotated pages. A scan
    # simply has no words. Neither case should impede normal OCR association.
    if page.rotation or page.rect.is_empty:
        return
    try:
        words = page.get_text("words")
    except (RuntimeError, ValueError):
        return
    counts = Counter(w[5:7] for w in words)
    width, height = page.rect.width, page.rect.height
    for x0, y0, x1, y1, word, block, line, *_ in words:
        raw = unicodedata.normalize("NFKC", word).strip()
        if not (raw.startswith("(") and raw.endswith(")") and LABEL.fullmatch(raw[1:-1])):
            continue
        # Never borrow a parenthesized reference in the middle of prose.
        if counts[block, line] != 1 or not (.36 <= x1 / width <= .50 or .76 <= x1 / width <= .995):
            continue
        yield raw[1:-1], (x0 / width, y0 / height, x1 / width, y1 / height)


def _score(formula, number, native):
    left, top, right, bottom = formula
    x, y, end, base = number
    if top >= bottom or base <= y or end <= (left + right) / 2:
        return None
    # Permit a centered single-column formula spanning the gutter.
    if (left + right < 1) != (x < .5) and not (left < .47 and right > .53 and x >= right):
        return None
    gap = x - right
    overlap = min(bottom, base) - max(top, y)
    fraction = overlap / min(bottom - top, base - y)
    if native:
        if not (-.003 <= gap <= .32 and fraction >= .55):
            return None
    elif gap >= .42 or overlap < -.006:
        return None
    # A short equation can be directly above a longer one. Vertical
    # agreement must dominate the distance to the right margin.
    return (overlap <= 0, round(1 - fraction, 3), abs(top + bottom - y - base) / 2, abs(gap))


def attach_equation_labels(blocks: list[Block], document=None) -> None:
    equations = defaultdict(list)
    printed = defaultdict(list)
    for block in blocks:
        if len(block.bbox) != 4:
            continue
        if block.type is BlockType.EQUATION_BLOCK:
            equations[block.page].append(block)
        elif block.layout_label == "formula_number":
            label = unicodedata.normalize("NFKC", block.content.text or "").strip("() \t\n")
            if LABEL.fullmatch(label):
                printed[block.page].append((label, block.bbox))

    for page_no, formulas in equations.items():
        sources = [(False, printed[page_no])]
        if document is not None and 1 <= page_no <= len(document) and len(printed[page_no]) < len(formulas):
            sources.append((True, _native_labels(document[page_no - 1])))
        used = {f.content.note.strip("() ") for f in formulas if f.content.note}
        for native, labels in sources:
            matches = []
            for label, box in labels:
                candidates = []
                for index, formula in enumerate(formulas):
                    score = _score(formula.bbox, box, native)
                    if score is not None:
                        candidates.append((score, index))
                candidates.sort()
                if not candidates or (len(candidates) > 1 and candidates[0][0] == candidates[1][0]):
                    continue
                score, index = candidates[0]
                matches.append((score, index, label))
            for _, index, label in sorted(matches):
                formula = formulas[index]
                if formula.content.note or r"\tag" in (formula.content.latex or "") or label in used:
                    continue
                formula.content.note = label
                used.add(label)
