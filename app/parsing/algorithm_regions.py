"""Find ruled algorithms from PDF evidence. Coordinates are PDF points."""
from statistics import median
import pymupdf as fitz

from app.parsing.pseudocode import has_statements, is_title


def ruled_regions(page, rows):
    headers = [(r, text) for r, text, _ in rows if is_title(text)]
    if not headers or page.rotation:
        return []
    try:
        rules = sorted((fitz.Rect(p["rect"]) for p in page.get_cdrawings() if "rect" in p),
                       key=lambda r: r.y0)
    except (RuntimeError, ValueError, AttributeError):
        return []
    rules = [r for r in rules if r.height <= 1.8 and r.width > page.rect.width * .2]
    result = []
    for heading, _ in headers:
        top = min((r for r in rules if -3 <= heading.x0 - r.x0 < 18
                   and r.x1 >= heading.x1 - 12 and abs(heading.y0 - r.y0) <= 6),
                  key=lambda r: abs(heading.y0 - r.y0), default=None)
        if top is None:
            continue
        for bottom in rules:
            if not (28 < bottom.y0 - top.y0 < page.rect.height * .85
                    and abs(bottom.x0 - top.x0) <= 3 and abs(bottom.x1 - top.x1) <= 3):
                continue
            inner = [(r, t) for r, t, _ in rows if top.x0 - 2 <= r.x0 < top.x1
                     and top.y0 < (r.y0 + r.y1) / 2 < bottom.y0]
            if sum(is_title(t) for _, t in inner) > 1:
                break
            if not has_statements("\n".join(t for _, t in inner)):
                continue
            # Some publishers allow the last formula to overhang the rule.
            end = max([top.x1] + [r.x1 for r, _ in inner if r.x1 <= top.x1 + 35])
            result.append(fitz.Rect(top.x0, top.y0, end, bottom.y1) & page.rect)
            break
    return result


def _box(rect, label):
    return dict(zip(("x0", "y0", "x1", "y1"), tuple(rect)), boxclass=label)


def place_regions(boxes, regions, kind="algorithm"):
    """Reserve algorithm areas before giving each line a single owner.

    A layout box may cross columns or span both prose and an algorithm.
    Preserve its substantial exterior, including neighbouring figures.
    """
    for region in regions:
        result = []
        inserted = False
        for box in boxes:
            rect = fitz.Rect(*(box[k] for k in ("x0", "y0", "x1", "y1")))
            hit = region & rect
            if hit.is_empty or hit.get_area() < .45 * min(rect.get_area(), region.get_area()):
                result.append(box)
                continue
            before = fitz.Rect(rect.x0, rect.y0, rect.x1, hit.y0)
            after = fitz.Rect(rect.x0, hit.y1, rect.x1, rect.y1)
            left = fitz.Rect(rect.x0, hit.y0, hit.x0, hit.y1)
            right = fitz.Rect(hit.x1, hit.y0, rect.x1, hit.y1)
            label = "picture" if box.get("boxclass") in {"picture", "table", "formula"} else "text"
            for part in (before, left):
                if part.height > 10 and part.width > 32:
                    result.append(_box(part, label))
            if not inserted:
                result.append(_box(region, kind))
                inserted = True
            for part in (right, after):
                if part.height > 10 and part.width > 32:
                    result.append(_box(part, label))
        if not inserted:
            pos = next((i for i, b in enumerate(result) if b["y0"] >= region.y1
                        and region.x0 <= (b["x0"] + b["x1"]) / 2 <= region.x1), len(result))
            result.insert(pos, _box(region, kind))
        boxes[:] = result


def code_lines(rows):
    """Estimate indentation from *physical* line offsets, never from keywords."""
    if not rows:
        return ""
    left = min(r.x0 for r, _, _ in rows)
    pitch = max(2., median(r.height for r, _, _ in rows) * .46)
    lines = []
    base = None
    for r, text, line in rows:
        baseline = min(s["origin"][1] for s in line["spans"] if s["text"].strip())
        if base is not None and abs(baseline - base) < pitch * .6:
            lines[-1] += " " + text
        else:
            lines.append(" " * min(48, round((r.x0 - left) / pitch)) + text)
            base = baseline
    return "\n".join(lines)
