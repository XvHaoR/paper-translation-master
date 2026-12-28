"""Distinguish repeated running text from headings printed in the paper."""
from collections import defaultdict
from dataclasses import dataclass
import re
import unicodedata

import pymupdf


@dataclass
class MarginLine:
    page: int
    edge: str
    text: str
    rect: pymupdf.Rect
    x: float
    y: float


def _text(value):
    return ' '.join(unicodedata.normalize('NFKC', value).casefold().split())


def _signature(text, page):
    folio = re.fullmatch(r'(?:page\s+)?(\d+)(?:\s+(?:of|/)\s+\d+)?', text)
    if folio:
        # Consecutive printed page numbers may start after some front matter.
        return ('folio', int(folio[1]) - page)
    return ('text', text)


def running_margins(document, pages):
    """Match isolated, similarly typeset outer lines on three distinct pages.

    Nearby pages provide witnesses when only a page range is requested. The
    original PDF and layout box indices are preserved.
    """
    sampled = {p for number in pages for p in range(max(1, number-4), min(len(document), number+4)+1)}
    candidates = defaultdict(list)
    for number in sorted(sampled):
        page = document[number-1]
        width, height = page.cropbox.width, page.cropbox.height
        for edge, lo, hi in (('header', 0, .13), ('footer', .87, 1)):
            clip = pymupdf.Rect(0, lo*height, width, hi*height)
            data = page.get_text('rawdict', clip=clip, flags=pymupdf.TEXTFLAGS_RAWDICT & ~pymupdf.TEXT_PRESERVE_IMAGES)
            lines = []
            for block in data['blocks']:
                for line in block.get('lines', []):
                    if line.get('dir',(1,0))[0] <= .98:
                        continue
                    # Publishers sometimes pad the left header with spaces
                    # extending into the right header. Only painted glyphs
                    # establish that two lines share a column.
                    rect = pymupdf.Rect()
                    spans = []
                    for span in line['spans']:
                        chars = span['chars']
                        for char in chars:
                            if char['c'].strip():
                                rect |= pymupdf.Rect(char['bbox'])
                        spans.append(dict(font=span['font'], size=span['size'],
                                          text=''.join(c['c'] for c in chars)))
                    if not rect.is_empty:
                        lines.append((rect, spans))
            for rect, spans in lines:
                if (edge == 'header' and rect.y1 > .087*height or
                        edge == 'footer' and rect.y0 < .915*height):
                    continue
                if any(min(rect.x1,r.x1)-max(rect.x0,r.x0) > .5*min(rect.width,r.width)
                       and (r.y0 < rect.y0-.5*rect.height if edge == 'header'
                            else r.y1 > rect.y1+.5*rect.height) for r,_ in lines):
                    continue  # Another line in this column is closer to the page edge.
                # Rows packed directly against the next line are often a table
                # or a paragraph beginning at the top of consecutive pages.
                if any(r != rect and min(rect.x1,r.x1)-max(rect.x0,r.x0) > .5*min(rect.width,r.width)
                       and (rect.y0 < r.y0 < rect.y1+.004*height if edge == 'header'
                            else rect.y0-.004*height < r.y1 < rect.y1) for r,_ in lines):
                    continue
                text = _text(''.join(s['text'] for s in spans))
                if not text or len(text) > 180:
                    continue
                style = max(spans, key=lambda s: len(s['text']))
                key = (edge, _signature(text,number), style['font'], round(style['size']*2))
                candidates[key].append(MarginLine(number, edge, text, rect, rect.x0/width,
                                                   (rect.y0+rect.y1)/(2*height)))
    result = defaultdict(list)
    requested = set(pages)
    for group in candidates.values():
        # Track left/right positions separately (also handles alternating folios).
        positions = []
        for line in group:
            for lines in positions:
                if abs(line.x-lines[0].x) <= .016 and abs(line.y-lines[0].y) <= .005:
                    lines.append(line)
                    break
            else:
                positions.append([line])
        for lines in positions:
            if len({line.page for line in lines}) >= 3:
                for line in lines:
                    if line.page in requested:
                        result[line.page].append(line)
    return result


def exclude_running_text(page, boxes, margins):
    """Mask a confirmed header/footer or trim it off a mixed text box."""
    if not margins:
        return boxes
    result = []
    for box in boxes:
        if box.get('boxclass','text') in {'text','section-header','footnote','list-item'}:
            for line in margins:
                rect = pymupdf.Rect(*(box[k] for k in ('x0','y0','x1','y1')))
                if not rect.contains((line.rect.tl+line.rect.br)/2):
                    continue
                # Use the same padding as text extraction. Layout bounds may be
                # tighter than font ascenders/descenders on the physical line.
                raw = _text(page.get_textbox(rect + (-.7,-.7,.7,.7)))
                if raw == line.text:
                    box = dict(box, boxclass='page-'+line.edge)
                    break
                if line.edge == 'header' and raw.startswith(line.text+' '):
                    trimmed = pymupdf.Rect(rect)
                    trimmed.y0 = max(rect.y0, line.rect.y1+.8)
                    expected = raw[len(line.text):].strip()
                elif line.edge == 'footer' and raw.endswith(' '+line.text):
                    trimmed = pymupdf.Rect(rect)
                    trimmed.y1 = min(rect.y1, line.rect.y0-.8)
                    expected = raw[:-len(line.text)].strip()
                else:
                    continue
                if _text(page.get_textbox(trimmed + (-.7,-.7,.7,.7))) == expected:
                    box = dict(box, y0=trimmed.y0, y1=trimmed.y1)
        result.append(box)
    return result
