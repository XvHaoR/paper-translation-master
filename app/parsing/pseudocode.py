"""Conservative recognition of pseudocode, shared by OCR and native PDF reading.

Do not translate, re-indent or try to "fix" a model's math inside an algorithm.
Preserve its original lines and the PDF regions the reader can check against.
"""
import re

from app.models.ir import BlockType as T

_TITLE = re.compile(
    r"^\s*(?:#{1,6}\s*)?(?:\*\*)?(?:algorithm(?:e)?|algoritmo|pseudo[- ]?code|"
    r"算法|演算法|伪代码|偽代碼|アルゴリズム)\s*[A-Z]?\d+(?:[.‑-]\d+)*(?=[\s:：.|*]|$)", re.I)
_STATEMENT = re.compile(
    r"^\s*(?:\d+\s*[:.)]\s*)?(?:(?:inputs?|outputs?|requires?|ensures?|given|"
    r"输入|输出|輸入|輸出|返回|初始化)\s*[:：]|(?:for(?:\s+each)?|while|if)\b.*\b(?:do|then)\b|"
    r"(?:end(?:if|for|while)?|return|else|repeat|until|initialize|function|procedure|break)\b|"
    r"(?:若|如果|否则|否則|返回|结束|結束|对于|對於)|.{0,60}(?:←|\\leftarrow\b|:=))", re.I)
_RAW = {T.CODE, T.ALGORITHM}
_CANDIDATE = {T.PARAGRAPH, T.HEADING, T.CAPTION, T.LIST, T.UNKNOWN, *_RAW}


def is_title(text):
    return bool(_TITLE.match(text or ""))


def has_statements(text):
    return sum(1 for line in text.splitlines() if _STATEMENT.match(line)) >= 2


def _adjacent(a, b):
    if a.page != b.page or len(a.bbox) != 4 or len(b.bbox) != 4:
        return False
    x, y, right, bottom = a.bbox
    left, top, end, _ = b.bbox
    overlap = min(right, end) - max(x, left)
    return (y <= top and -.025 <= top - bottom <= .035 and abs(x - left) <= .09
            and overlap > .45 * min(right - x, end - left))


def _text(block):
    return block.content.text or "\n".join(block.content.items or [])


def restore_labels(blocks):
    """Also accept old IRs where the label survived but the type was unknown."""
    from app.parsing.page_strategy import map_label_to_block_type

    for block in blocks:
        if block.type is T.UNKNOWN and block.layout_label:
            kind = T(map_label_to_block_type(block.layout_label))
            if kind in _RAW:
                block.type = kind
    return blocks


def restore_prepared(blocks, edited=()):
    """Recover a split algorithm without changing any existing annotation IDs."""
    restore_labels(blocks)
    for title, body in zip(blocks, blocks[1:]):
        if (title.id in edited or body.id in edited or "manual" in (body.placement, title.placement)
                or title.type not in _CANDIDATE or body.type not in (T.PARAGRAPH, T.UNKNOWN)
                or not is_title(_text(title)) or has_statements(_text(title)) or is_title(_text(body))
                or not _adjacent(title, body) or not has_statements(_text(body))):
            continue
        # The separate title can still be translated, never the assignments.
        body.type = T.ALGORITHM
    return blocks


def _labelled_equations(text):
    """Require multiple prose labels with the same explicit math left-hand side."""
    if is_title(text) or has_statements(text):
        return None
    lines = [s.strip() for s in text.splitlines() if s.strip()]
    if not 2 <= len(lines) <= 12:
        return None
    left = set()
    for line in lines:
        match = re.fullmatch(r"([^$]{2,100})\$\s*([^=$]{1,90})=([^$]+)\$\s*[.,;]?", line)
        if not match or _STATEMENT.match(line) or not any(c.isalpha() for c in match[1]):
            return None
        left.add(match[2].strip())
    return lines if len(left) == 1 else None


_STEP = re.compile(r"(?:^|(?<=[\s。；：]))([1-9]\d?)[)）](?=\s|[\u3400-\u9fff])")
_INSTITUTION = re.compile(
    r"\b(?:universit\w*|univ|institut\w*|college|laborator\w*|observator\w*|"
    r"department|school|hospital|academy)\b|大学|大學|研究所|实验室|實驗室", re.I)


def _affiliation_rows(text):
    """An OCR algorithm box can actually contain a long list of affiliations."""
    rows = [line.strip() for line in text.splitlines() if line.strip()]
    if len(rows) < 3 or is_title(text) or has_statements(text):
        return None
    numbers = []
    for row in rows:
        label = re.match(r"^(\d{1,4})\s+(.+)", row)
        if (not label or len(label[2]) < 10 or _STATEMENT.match(label[2]) or not re.search(r"[,，]", row)
                or re.search(r"←|:=|\\leftarrow\b|[={}]", row)):
            return None
        numbers.append(int(label[1]))
    if any(b != a + 1 for a, b in zip(numbers, numbers[1:])):
        return None
    return rows if sum(bool(_INSTITUTION.search(s)) for s in rows) * 3 >= len(rows) * 2 else None


def prose_steps(text):
    """Keep printed numbers, including duplicates, and ignore math/citations."""
    masked = re.sub(r"(?<!\\)\$[^$\n]+(?<!\\)\$", lambda m: " " * len(m[0]), text)
    markers = list(_STEP.finditer(masked))
    if not markers or len(markers) > 100:
        return "", []
    title = text[:markers[0].start()].strip()
    steps = [(m.group(1), text[m.end():markers[i+1].start() if i+1 < len(markers) else None].strip())
             for i, m in enumerate(markers)]
    return title, steps


def _mark_steps(blocks):
    # Numbered *prose* such as "Algorithm 1. 1) Draw ... 2) Compute ..."
    # should be translated. An intervening display does not end the list.
    previous = None
    for block in blocks:
        if block.type in (T.EQUATION_BLOCK, T.EQUATION_INLINE) and block.placement != "manual":
            continue
        prior, previous = previous, None
        if block.type is not T.PARAGRAPH or block.placement == "manual":
            continue
        text = block.content.text or ""
        if not (is_title(text) or prior and _STEP.match(text)):
            continue
        title, steps = prose_steps(text)
        if not steps or any(len(s) < 5 for _, s in steps):
            continue
        start = int(steps[0][0])
        if title:
            if len(steps) < 2 or not is_title(title) or start != 1 or len(title) > 130:
                continue
        elif not prior or prior != (block.page, start):
            continue
        numbers = [int(n) for n, _ in steps]
        if any(b-a not in (0, 1) for a, b in zip(numbers, numbers[1:])):
            continue
        block.layout_label = "algorithm_steps"
        previous = (block.page, numbers[-1]+1)


def recover_algorithms(blocks):
    restore_labels(blocks)
    output = []
    for block in blocks:
        text = _text(block)
        if block.type not in _CANDIDATE or block.placement == "manual":
            output.append(block)
            continue
        if block.type is T.ALGORITHM and (items := _affiliation_rows(text)):
            block.type = T.LIST
            block.layout_label = "affiliation_list"
            block.content.items = items
            output.append(block)
            continue
        if block.type is T.ALGORITHM and (items := _labelled_equations(text)):
            # Some OCR models call rows comparing loss functions an algorithm.
            block.type = T.LIST
            block.layout_label = "formula_list"
            block.content.items = items
            output.append(block)
            continue
        if is_title(text) and has_statements(text):
            block.type = T.ALGORITHM
            block.content.text = text
        # A cross-reference in prose, an adjacent equation or an unrelated
        # numbered list must never turn the following paragraph into code.
        title = output[-1] if output else None
        if (title and title.type in _CANDIDATE and title.placement != "manual"
                and not is_title(text) and (block.type is T.ALGORITHM or has_statements(text))
                and is_title(_text(title)) and not has_statements(_text(title))
                and _adjacent(title, block) and text.strip()):
            joined = title.model_copy(deep=True)
            joined.type = T.ALGORITHM
            joined.layout_label = "algorithm"
            joined.heading_level = joined.anchor_id = joined.anchor_kind = None
            joined.content.text = _text(title).rstrip("\n") + "\n" + text.lstrip("\n")
            joined.content.items = None
            joined.source.text = joined.content.text
            joined.source.regions = []
            for part in (title, block):
                joined.source.regions.extend(part.source.regions or [{"page": part.page, "bbox": part.bbox}])
            joined.bbox = [op(title.bbox[i], block.bbox[i]) for i, op in enumerate((min, min, max, max))]
            joined.quality.needs_review |= block.quality.needs_review
            joined.quality.warnings.extend(block.quality.warnings)
            joined.quality.confidence = min(title.quality.confidence, block.quality.confidence)
            output[-1] = joined
        else:
            output.append(block)
    _mark_steps(output)
    for block in output:
        if block.type is not T.ALGORITHM or block.placement == "manual":
            continue
        # Highlight likely OCR artefacts without guessing what they mean.
        text = _text(block)
        if re.search(r"(?:\\leftarrow\b|←)\s*(?:=|←|\\leftarrow\b)", text):
            warning = "伪代码中有连续赋值符号，请对照原图核对。"
        elif is_title(text) and len(text.strip().splitlines()) == 1:
            warning = "伪代码可能缺少正文或换行，请对照原图核对。"
        else:
            continue
        block.quality.needs_review = True
        if warning not in block.quality.warnings:
            block.quality.warnings.append(warning)
    return output
