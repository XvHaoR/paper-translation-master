"""Recognize article front matter when the layout engine returns a two-column table."""
import math
import re


_ABSTRACT_LABEL = re.compile(r"^\s*a\s*b\s*s\s*t\s*r\s*a\s*c\s*t\b\s*[:.：]?\s*", re.I)
_META_LABELS = {"articleinfo", "articleinformation", "keywords", "indexterms"}


def abstract_body(text):
    """The reader supplies the heading. SourceInfo still has the printed label."""
    return _ABSTRACT_LABEL.sub("", text, count=1)


def _front_columns(box):
    table = box.get("table") or {}
    values, cells = table.get("extract"), table.get("cells")
    for matrix in (values, cells):
        if not isinstance(matrix, list) or len(matrix) != 2 or any(
            not isinstance(row, list) or len(row) != 2 for row in matrix
        ):
            return None
    labels = ["".join(str(value).casefold().split()).strip(":.") for value in values[0]]
    if "abstract" not in labels:
        return None
    abstract = labels.index("abstract")
    meta = 1 - abstract
    if labels[meta] not in _META_LABELS or len(str(values[1][abstract] or "").strip()) < 100:
        return None
    if labels[meta].startswith("article") and not re.match(
        r"\s*(?:key\s*words|index terms)\b", str(values[1][meta] or ""), re.I
    ):
        return None

    # A real cell grid must support the proposed split. Never manufacture
    # column coordinates from cell text or from the page midpoint.
    columns = []
    for index in range(2):
        head, body = cells[0][index], cells[1][index]
        for rect in (head, body):
            if not isinstance(rect, (tuple, list)) or len(rect) != 4 or not all(
                isinstance(v, (int, float)) and math.isfinite(v) for v in rect
            ) or rect[0] >= rect[2] or rect[1] >= rect[3]:
                return None
        if max(abs(head[0]-body[0]), abs(head[2]-body[2]), abs(head[3]-body[1])) > 2:
            return None
        columns.append(dict(x0=min(head[0], body[0]), y0=head[1],
                            x1=max(head[2], body[2]), y1=body[3],
                            boxclass="abstract" if index == abstract else "text"))
    if columns[0]["x1"] > columns[1]["x0"] + 1:
        return None
    return [columns[abstract], columns[meta]]


def expand_front_matter_cells(boxes):
    result = []
    headings = []
    for box in boxes:
        if box.get("boxclass") in {"title", "section-header"}:
            headings.append(box)
        if box.get("boxclass") == "table" and any(h["y1"] <= box["y0"] for h in headings):
            columns = _front_columns(box)
            if columns:
                result.extend(columns)
                continue
        result.append(box)
    return result
