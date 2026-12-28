"""Recover prose flow without losing the physical PDF regions it came from."""
from __future__ import annotations

import re
import unicodedata
from collections import Counter
from itertools import groupby

from app.models.ir import BlockType
from app.parsing.author_notes import collect_author_notes
from app.parsing.figure_panels import FIGURE_NUMBER

PARSER_VERSION = "native-layout-v10-formula-edges"

BODY = {BlockType.PARAGRAPH, BlockType.ABSTRACT}
MEDIA = {BlockType.TABLE, BlockType.FIGURE}
FLOAT = MEDIA | {BlockType.CAPTION}
_LABEL = r"^\s*(?P<kind>table|fig(?:ure)?\.?|[图表])\s*(?:S?\d+[a-z]?|[IVXLCDM]+)"
CAPTION = re.compile(_LABEL + r"[.:：。、]\s*", re.I)
NUMBER = re.compile(_LABEL + r"[.:：。、]?\s*$", re.I)
TABLE_NOTE = re.compile(r"^\s*\(?(?:(?:bold(?:face)?|italics?|underlin(?:e|ing))\s+(?:indicates?|denotes?|marks?)\b"
                        r"|[^()]{1,36}\bis (?:lower|higher)[- ](?:(?:is|the)[- ])?better\b"
                        r"|(?:notes?|abbreviations?|symbols?|legend|units?|注释?|缩写|符号说明)\s*[:：]\s*\S)", re.I)
_GLOSS_ENTRY = re.compile(r"(?P<key>[A-Z][A-Z0-9/-]{0,9}|[α-ω†‡*])"
                          r"(?:\s*(?P<separator>[:=–—])\s*|\s+)"
                          r"(?P<definition>[\w][\w() +/‐–-]{0,55})")
COMPOUND_PREFIX = {"open", "fine", "spatial", "region", "vision", "language", "ground", "state",
                   "real", "large", "small", "high", "low", "multi", "cross", "self", "semi", "non"}


def vocabulary(text):
    return Counter(word.lower() for word in re.findall(r"[A-Za-z]+(?:-[A-Za-z]+)*", text))


def join_text(left, right, lexicon=None):
    left, right = left.rstrip(), right.lstrip()
    if not left or not right:
        return left + right
    match = re.search(r"([A-Za-z]+(?:-[A-Za-z]+)*)-\Z", left)
    # A capital may begin a new name or sentence. Reconnect only when the
    # same paper contains the full spelling, preferring a witnessed hyphen.
    if match and lexicon and right[0].isupper() and (
            not match.start() or not re.match(r"[A-Za-z0-9_]", left[match.start()-1])):
        continuation = re.match(r"([A-Z][A-Za-z]+)(?![A-Za-z0-9_])", right)
        if continuation:
            prefix, suffix = match[1].lower(), continuation[1].lower()
            if lexicon.get(prefix + "-" + suffix):
                return left + right
            if lexicon.get(prefix + suffix):
                return left[:-1] + right
    word = re.match(r"([a-z][A-Za-z]*)", right)
    if match and word:
        prefix, suffix = match[1].lower(), word[1].lower()
        joined, hyphenated = prefix + suffix, prefix + "-" + suffix
        # Prefer an unbroken spelling elsewhere in this PDF. Preserve an
        # existing compound (ground-and-refer) and semantic compound prefixes.
        keep = bool(lexicon and lexicon.get(hyphenated))
        if not keep and not (lexicon and lexicon.get(joined)):
            keep = "-" in prefix or prefix in COMPOUND_PREFIX
        return (left if keep else left[:-1]) + right
    if re.search(r"[\u3400-\u9fff]\Z", left) and re.match(r"[\u3400-\u9fff]", right):
        return left + right
    return left + " " + right


def _overlap(a, b):
    return max(0, min(a[2], b[2]) - max(a[0], b[0])) / max(.001, min(a[2]-a[0], b[2]-b[0]))


def _attach_caption(block, media, placement):
    block.type = BlockType.CAPTION
    block.heading_level = None
    block.layout_label = 'table_caption' if media.type is BlockType.TABLE else 'figure_caption'
    block.anchor_id, block.anchor_kind, block.placement = media.id, media.type.value, placement


def _is_table_note(block):
    # The exact source retains Unicode mathematical letters when displayed
    # content already contains TeX. Compare their canonical letter forms.
    text = unicodedata.normalize('NFKC', block.source.text or block.content.text or '').strip()
    if TABLE_NOTE.match(text):
        return True
    fields = re.split(r'\s*[,;，；]\s*', text.strip('().。 '))
    if not 2 <= len(fields) <= 24:
        return False
    keys = set()
    for field in fields:
        pair = _GLOSS_ENTRY.fullmatch(field)
        if not pair or pair['key'] in keys:
            return False
        definition = pair['definition']
        if len(definition.split()) > 7 or not (pair['separator'] or definition[0].isupper()
                                                or '\u3400' <= definition[0] <= '\u9fff'):
            return False
        keys.add(pair['key'])
    return True


def _attach_table_notes(blocks):
    tables = [b for b in blocks if b.type is BlockType.TABLE and len(b.bbox) == 4]
    for note in blocks:
        if (note.type not in BODY | {BlockType.CAPTION, BlockType.FOOTNOTE} or note.anchor_id
                or len(note.bbox) != 4 or note.bbox[3]-note.bbox[1] > .065 or not _is_table_note(note)):
            continue
        candidates = []
        for table in tables:
            gap = note.bbox[1]-table.bbox[3]
            if table.page != note.page or not -.008 <= gap <= .035 or _overlap(note.bbox,table.bbox) < .75:
                continue
            if any(b is not note and b is not table and b.page == note.page and len(b.bbox) == 4
                   and b.anchor_id != table.id and table.bbox[3] < (b.bbox[1]+b.bbox[3])/2 < note.bbox[1]
                   and _overlap(b.bbox,note.bbox) > .5 for b in blocks):
                continue
            candidates.append((gap,table))
        if candidates:
            owner = min(candidates, key=lambda pair: abs(pair[0]))[1]
            _attach_caption(note, owner, 'after')
            note.layout_label = 'table_note'


def associate_captions(blocks):
    """Recover misclassified captions only with a nearby matching media box."""
    absorbed = set()
    for index, block in enumerate(blocks):
        if block.id in absorbed:
            continue
        if block.type not in BODY | {BlockType.CAPTION, BlockType.HEADING} or len(block.bbox) != 4:
            continue
        text = block.content.text or ""
        number = NUMBER.fullmatch(text)
        match = number or CAPTION.match(text)
        if not match:
            continue
        kind = BlockType.TABLE if match['kind'].lower() in {'table', '表'} else BlockType.FIGURE
        candidates = []
        for media in blocks:
            if media.type is not kind or media.page != block.page or len(media.bbox) != 4:
                continue
            a, b = block.bbox, media.bbox
            gap = max(0, a[1]-b[3], b[1]-a[3])
            if _overlap(a, b) < .6 or gap > .085:
                continue
            # A body paragraph between them is evidence against attachment.
            top, bottom = min(a[3], b[3]), max(a[1], b[1])
            if any(x is not block and x.type in BODY and x.page == block.page and len(x.bbox) == 4
                   and not (number and index + 1 < len(blocks) and x is blocks[index + 1]
                            and _caption_title_line(x, block, media))
                   and top < (x.bbox[1]+x.bbox[3])/2 < bottom and _overlap(x.bbox, a) > .5 for x in blocks):
                continue
            candidates.append((gap + abs((a[0]+a[2]-b[0]-b[2])/2)*.15, media))
        if not candidates:
            continue
        media = min(candidates, key=lambda value: value[0])[1]
        # A caption spanning neighbouring figure panels belongs after the last
        # panel. Choosing the closest horizontal centre can split the grid.
        if kind is BlockType.FIGURE and index and blocks[index-1].type is kind:
            last = blocks[index-1]
            if any(panel is last for _, panel in candidates) and last.bbox[3] <= block.bbox[1]+.01:
                media = last
        placement = 'before' if kind is BlockType.TABLE or block.bbox[3] <= media.bbox[1]+.005 else 'after'
        _attach_caption(block, media, placement)
        if media.type is BlockType.FIGURE:
            figure_number = FIGURE_NUMBER.match(text)
            if figure_number:
                media.content.note = '图 ' + figure_number[1]
        if number and index+1 < len(blocks) and _caption_title_line(blocks[index+1], block, media):
            line = blocks[index+1]
            _merge(block, line)
            absorbed.add(line.id)
    remaining = [b for b in blocks if b.id not in absorbed]
    _attach_table_notes(remaining)
    return remaining


def _caption_title_line(line, label, media):
    if (line.type not in BODY | {BlockType.CAPTION, BlockType.HEADING} or line.page != media.page
            or len(line.bbox) != 4 or not 0 < len(line.content.text or '') <= 750
            or line.bbox[3]-line.bbox[1] > .09 or not -.005 <= line.bbox[1]-label.bbox[3] <= .018
            or _overlap(line.bbox, media.bbox) < .8 or _overlap(line.bbox, label.bbox) < .6
            or CAPTION.match(line.content.text) or NUMBER.fullmatch(line.content.text)):
        return False
    # Above the image/table the two adjacent lines are bounded by the media.
    # Beneath it, require caption typography/alignment as additional
    # evidence, so a normal body paragraph is not swallowed after a bare label.
    if -.005 <= media.bbox[1]-line.bbox[3] <= .045:
        return True
    centered = abs((line.bbox[0]+line.bbox[2]-label.bbox[0]-label.bbox[2])/2) <= .03
    return (-.005 <= label.bbox[1]-media.bbox[3] <= .035
            and (line.type is BlockType.CAPTION or line.content.text.isupper()
                 or centered and line.bbox[2]-line.bbox[0] < .85*(media.bbox[2]-media.bbox[0])))


def _regions(block):
    return block.source.regions or [{"page": block.page, "bbox": block.bbox}]


def _merge(current, block, lexicon=None):
    def components(b):
        return [{**r,'text':r.get('text',b.source.text or b.content.text),
                 'block_id':r.get('block_id',b.id)} for r in _regions(b)]
    current.source.regions = components(current) + components(block)
    current.content.text = join_text(current.content.text, block.content.text, lexicon)
    current.source.text = join_text(current.source.text or '', block.source.text or block.content.text, lexicon)
    current.content.inline_math.extend(block.content.inline_math)
    current.quality.needs_review |= block.quality.needs_review
    current.quality.warnings = list(dict.fromkeys(current.quality.warnings + block.quality.warnings))


def _starts_below_page_float(following, floats):
    """Test whether the leading floats account for the space above the text."""
    box = following.bbox
    band = sorted((b for b in floats if b.page == following.page and len(b.bbox) == 4
                   and b.bbox[1] < box[1] and _overlap(b.bbox, box) >= .55), key=lambda b: b.bbox[1])
    if not band or band[0].bbox[1] > .16 or not any(b.type in MEDIA for b in band):
        return False
    bottom = band[0].bbox[3]
    for block in band[1:]:
        if block.bbox[1]-bottom > .055:
            return False
        bottom = max(bottom, block.bbox[3])
    return -.015 <= box[1]-bottom <= .06


def _continues(previous, following, floats, author_gap=False):
    list_tail = previous.type is BlockType.LIST
    if (not list_tail and previous.type not in BODY) or following.type not in BODY:
        return False
    left, right = (previous.content.text or '').rstrip(), (following.content.text or '').lstrip()
    if not left or not right or re.search(r'[.!?。！？:：][\)\]”\"\u2019]*$', left):
        return False
    # A lowercase continuation is strong textual evidence. Uppercase starts,
    # numbered lists and headings remain separate rather than being guessed.
    first = (following.source.text or right).lstrip()
    clause_break = re.search(r'[;；][\)\]”\"\u2019]*$', left)
    if clause_break and not (first[0].islower() or '\u3400' <= first[0] <= '\u9fff'):
        return False
    math_tail = right.startswith('$') and ((previous.source.text or left).rstrip().endswith(('∈', '=', '×')) or
                                           re.search(r'\b(?:the|of|of the|denoted by)\Z', left))
    metric_tail = re.match(r'[A-Za-z]+@\d+\b', first) and re.search(r'\b(?:highest|lowest|best|worst)$', left)
    # A parenthetical measurement followed by lowercase prose can complete
    # an unfinished noun phrase. Bare integers in parentheses may be list
    # markers, and a standalone equation/heading remains a boundary.
    value_tail = re.match(r'^[（(]\s*[+\-−]?(?:\d*[.,]\d+(?:[eE][+\-−]?\d+)?'
                          r'|\d+[eE][+\-−]?\d+|\d+(?=\s*%))\s*%?\s*[)）]\s+[a-z]', first)
    if not (first[0].islower() or '\u3400' <= first[0] <= '\u9fff' or math_tail or metric_tail or value_tail):
        return False
    last = _regions(previous)[-1]
    page, a, b = last['page'], last['bbox'], following.bbox
    if len(a) != 4 or len(b) != 4:
        return False
    if list_tail:
        # A noun phrase in a bullet is often complete without a full stop.
        # Require an actual page break and a visibly unfinished clause before
        # appending unmarked prose to a list. A new item keeps its own marker.
        if (following.type is not BlockType.PARAGRAPH or following.page != page + 1
                or a[3] < .76 or not first[0].islower()
                or not re.match(r'^\s*[•●▪◦‣\u25cf]', previous.source.text or left)
                or not re.search(r'(?:[,，]|\b(?:and|or|of|to|with|the)|[‐-])$', left, re.I)
                or not (b[1] <= .23 or _starts_below_page_float(following, floats))):
            return False
    if following.page > page:
        intervening = {b.page for b in floats if b.type in MEDIA}
        if (any(b.layout_label == 'page-preview' for b in floats)
                or any(n not in intervening for n in range(page+1, following.page))):
            return False
        return a[3] > .55 and (b[1] < .65 or _starts_below_page_float(following, floats))
    if following.page != page:
        return False
    same_column = _overlap(a, b) > .7 and -.015 <= b[1]-a[3] <= (.65 if floats or author_gap else .08)
    next_column = b[0] >= a[2]-.025 and a[3] > b[1]+.12
    return (same_column and not clause_break) or next_column


def _reference_number(block):
    if block.type in {BlockType.LIST, BlockType.REFERENCE}:
        match = re.match(r'\s*\[(\d+)\]', block.content.text or '')
        if match:
            return int(match[1])
    return None


def _section_number(block):
    text = block.content.text or ''
    letter = re.match(r'^\s*([A-Z])[.)]\s+', text)
    if letter:
        return 'letter', ord(letter[1])
    decimal = re.match(r'^\s*(\d+(?:\.\d+)*)[.)]?\s+[^\d]', text)
    if decimal:
        parent, _, last = decimal[1].rpartition('.')
        return parent, int(last)
    return None


def _repair_band(band):
    """Override model order only with a clear gutter and a textual order witness."""
    evidence = [b for b in band if (b.type in BODY or _reference_number(b) is not None)
                and .18 <= b.bbox[2]-b.bbox[0] <= .51 and b.bbox[3]-b.bbox[1] >= .025]
    intervals = sorted((b.bbox[0], b.bbox[2]) for b in evidence)
    columns = []
    for x0, x1 in intervals:
        if columns and x0 < columns[-1][1]+.008:
            columns[-1][1] = max(columns[-1][1], x1)
        else:
            columns.append([x0, x1])
    if len(columns) not in (2, 3):
        return band
    gutters = [(a[1]+b[0])/2 for a,b in zip(columns,columns[1:])]
    if (min(gutters) < .20 or max(gutters) > .80
            or any(b[0]-a[1] > .15 for a,b in zip(columns,columns[1:]))):
        return band
    # Keep a short centred heading or figure caption crossing the gutter in
    # place too. Each contiguous region has to justify its own reordering.
    result = []
    for spans, items in groupby(band, lambda b: any(b.bbox[0] < g < b.bbox[2] for g in gutters)):
        region = list(items)
        if spans:
            result.extend(region)
            continue
        sides = [[b for b in region if lo <= b.bbox[0] and b.bbox[2] <= hi]
                 for lo,hi in zip([0.,*gutters],[*gutters,1.])]
        ordered = [b for side in sides for b in side]
        if any(len(side) < 2 for side in sides) or len(ordered) != len(region) or ordered == region:
            result.extend(region)
            continue
        overlap = min(max(b.bbox[3] for b in side) for side in sides) - max(
            min(b.bbox[1] for b in side) for side in sides)
        if overlap < .09 or any(any(a.bbox[1] > b.bbox[1]+.025 for a,b in zip(side,side[1:]))
                                for side in sides):
            result.extend(region)
            continue
        labels = [[_section_number(b) for b in side if b.type is BlockType.HEADING] for side in sides]
        def witnessed(i):
            a, b = labels[i], labels[i+1]
            return (a and b and a[-1] and b[0] and a[-1][0] == b[0][0] and a[-1][1]+1 == b[0][1]
                    or _continues(sides[i][-1], sides[i+1][0], []))
        refs = [_reference_number(b) for b in ordered]
        numbered = all(n is not None for n in refs) and refs == list(range(refs[0], refs[0]+len(refs)))
        result.extend(ordered if numbered or all(witnessed(i) for i in range(len(sides)-1)) else region)
    return result


def _column_order(page):
    ordered = []
    for barrier, group in groupby(page, lambda b: len(b.bbox) != 4 or b.bbox[2]-b.bbox[0] > .55
                                 or b.type is BlockType.DOCUMENT_TITLE):
        group = list(group)
        ordered.extend(group if barrier else _repair_band(group))
    return ordered


def reconstruct(blocks, lexicon=None):
    """Defer floats until the paragraph ends; footnotes form a separate stream.

    Block.page/bbox keep their real physical location. reading_order is solely
    the logical display order, and merged blocks retain every source region.
    """
    pages, author_notes = [], {}
    for _, page in groupby(blocks, lambda b: b.page):
        page = _column_order(list(page))
        author_notes.update(collect_author_notes(page))
        pages.extend(associate_captions(page))
    detached = {b.id for notes in author_notes.values() for b in notes}
    notes, flow, pending = [], [], []
    current = None
    author_gap = False
    for block in pages:
        if block.id in detached:
            author_gap = True
            continue
        if block.type is BlockType.FOOTNOTE:
            block.placement = 'document_end'
            block.anchor_kind = 'document'
            notes.append(block)
            continue
        if block.type in FLOAT and current is not None:
            pending.append(block)
            continue
        if current is not None and _continues(current, block, pending, author_gap):
            author_gap = False
            _merge(current, block, lexicon)
            continue
        author_gap = False
        flow.extend(pending)
        pending = []
        flow.append(block)
        current = block if block.type in BODY or block.type is BlockType.LIST else None
    flow.extend(pending)
    # Move caption blocks together with their identified media. No text is
    # discarded; standalone captions retain their original place.
    captions = {}
    for block in flow:
        if block.type is BlockType.CAPTION and block.anchor_id:
            captions.setdefault(block.anchor_id, []).append(block)
    attached = {b.id for values in captions.values() for b in values}
    ordered = []
    for block in flow:
        if block.id in attached:
            continue
        labels = captions.get(block.id, [])
        ordered.extend(b for b in labels if b.placement == 'before')
        ordered.append(block)
        ordered.extend(author_notes.get(block.id, []))
        ordered.extend(b for b in labels if b.placement != 'before')
    ordered.extend(notes)
    for index, block in enumerate(ordered):
        block.reading_order = index
    return ordered
