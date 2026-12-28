"""Check simple comparisons against the visible PDF line and a lowered index.

Require both operands, a unique position, and a visibly smaller, lowered span.
Do not generalise to arbitrary TeX or infer a subscript from its spelling.
"""
import re

from app.models.ir import BlockType as T, SourceMethod

_PREFIX = r"(?i:when|if|for|where|当|當|若|如果)"
_LINE = re.compile(rf"({_PREFIX})\s*([a-zA-Z])\s*([<>≤≥=≠])\s*([a-zA-Z])_([a-zA-Z0-9]{{1,2}})([:：;,])")
_TAIL = re.compile(
    rf"(?<!\w)({_PREFIX})\s*(\$?)\s*([a-zA-Z])\s*"
    r"([<>≤≥=≠]|\\(?:leq?|geq?|ne(?:q)?))\s*([a-zA-Z])"
    r"(?:_?(?:\{([a-zA-Z0-9]{1,2})\}|([a-zA-Z0-9]{1,2})))?\s*\2\s*[:：;,]\s*$")
_OPERATORS = {"≤": r"\leq", "≥": r"\geq", "≠": r"\ne"}
_EQUIV = {r"\le": "≤", r"\ge": "≥", r"\neq": "≠", **{v:k for k,v in _OPERATORS.items()}}


def _physical_condition(line):
    spans = [s for s in line["spans"] if s["text"].strip()]
    if len(spans) < 3 or not spans[0]["size"]:
        return None
    reference = spans[0]
    expression = ""
    for span in spans:
        text = span["text"].strip()
        offset = (span["origin"][1] - reference["origin"][1]) / reference["size"]
        ratio = span["size"] / reference["size"]
        if .1 < offset < .45 and .48 <= ratio <= .88:
            expression += "_" + text
        elif abs(offset) < .07 and .85 <= ratio <= 1.15:
            expression += text
        else:
            return None
    return _LINE.fullmatch(expression)


def verify_conditions(page, rows, visible):
    candidates = []
    for r, text, line in rows:
        if len(text) > 42 or not re.match(_PREFIX, text):
            continue
        native = _physical_condition(line)
        if native:
            candidates.append((r, text, native))
    if not candidates:
        return
    w, h = page.rect.width, page.rect.height
    for block in visible:
        if block.type != T.PARAGRAPH or block.placement == "manual" or len(block.bbox) != 4:
            continue
        old = block.content.text or ""
        tail = _TAIL.search(old, max(0, len(old)-90))
        if not tail or old[:tail.start()].count("$") % 2:
            continue
        left, top, right, end = block.bbox
        hits = [(r, s, m) for r, s, m in candidates if
                left*w-2 <= r.x0 and r.x1 <= right*w+2 and top*h <= (r.y0+r.y1)/2 <= end*h+1
                and abs(r.y1-end*h) < r.height*.8 and tail[1].casefold() == m[1].casefold()
                and tail[3] == m[2] and tail[5] == m[4]]
        if len(hits) != 1:
            continue
        r, text, m = hits[0]
        script = tail[6] or tail[7]
        if script and script != m[5]:
            continue
        operator = _EQUIV.get(tail[4], tail[4])
        changed = operator != m[3]
        if changed and {operator, m[3]} not in ({"<", "≤"}, {">", "≥"}):
            continue  # never reverse the direction of a comparison
        if not changed and script and "_" in tail[0] and tail[2]:
            continue
        formula = f"{m[2]} {_OPERATORS.get(m[3], m[3])} {m[4]}_{{{m[5]}}}"
        replacement = f"{tail[1]} $ {formula} $" + m[6]
        block.content.text = old[:tail.start()] + replacement
        block.source.text = block.source.text or old
        block.source.method = SourceMethod.MIXED
        block.content.text_repairs.append({
            "before": tail[0], "after": replacement, "native": text,
            "bbox": [r.x0/w, r.y0/h, r.x1/w, r.y1/h], "method": "pdf-math-condition"})
        if changed:
            block.quality.needs_review = True
            message = "已按 PDF 文字层修正不等号，请核对原文。"
            if message not in block.quality.warnings:
                block.quality.warnings.append(message)
