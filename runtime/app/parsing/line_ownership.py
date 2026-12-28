"""Give each visible native PDF line one owner before extracting block text."""
from collections import defaultdict
from dataclasses import dataclass
import re

import pymupdf


VISUAL = {'table', 'picture', 'formula'}
MARGINS = {'page-header', 'page-footer'}
REFERENCE_HEADING = re.compile(r'^(?:(?:\d+|[IVXLCDM]+)[.)]?\s+)?'
                               r'(?:references|bibliography|références|参考文献)[\s.:：]*$', re.I)
REFERENCE_ENTRY = re.compile(r'^\s*(?:\[\d{1,4}\]|\d{1,4}[.)])\s*\S')


@dataclass
class SourceLine:
    id: str
    text: str
    rect: pymupdf.Rect
    vertical: bool


def _physical_lines(page):
    # A single MuPDF line can span a gutter (including a long string of
    # space glyphs). Split at a physical gap, never at a change of font.
    flags = pymupdf.TEXTFLAGS_RAWDICT & ~pymupdf.TEXT_PRESERVE_IMAGES
    for block in page.get_text('rawdict', flags=flags)['blocks']:
        for ordinal, line in enumerate(block.get('lines', [])):
            direction = line.get('dir', (1, 0))
            vertical = abs(direction[1]) > .95
            chars, bounds, last_ink = [], None, None
            part = 0
            for span in line['spans']:
                new_span = True
                for glyph in span['chars']:
                    char = glyph['c']
                    if not char.strip():
                        chars.append(char)
                        continue
                    rect = pymupdf.Rect(glyph['bbox'])
                    if rect.is_empty:
                        chars.append(char)
                        continue
                    if (last_ink is not None and direction[0] > .98
                            and rect.x0 - last_ink.x1 > max(4, span['size'] * 1.6)):
                        yield SourceLine(f"{block['number']}.{ordinal}.{part}", ''.join(chars).strip(), bounds, vertical)
                        part += 1
                        chars, bounds = [], None
                    elif (new_span and chars and chars[-1].isascii() and chars[-1].isalnum()
                          and char.isascii() and char.isalnum() and last_ink is not None
                          and direction[0] > .98
                          and rect.x0-last_ink.x1 > .20*span['size']
                          and abs(rect.y1-last_ink.y1) < .2*span['size']):
                        # A changed font/weight may start a new word with only
                        # a visual space and no encoded space character.
                        chars.append(' ')
                    chars.append(char)
                    bounds = rect if bounds is None else bounds | rect
                    last_ink = rect
                    new_span = False
            if bounds is not None:
                yield SourceLine(f"{block['number']}.{ordinal}.{part}", ''.join(chars).strip(), bounds, vertical)


def _compact(text):
    return ''.join(text.split())


def _line_hints(box):
    hints = defaultdict(list)
    for line in box.get('textlines') or []:
        text = ''.join(s.get('text', '') for s in line.get('spans', []))
        if text and line.get('bbox'):
            hints[_compact(text)].append(pymupdf.Rect(line['bbox']))
    return hints


def _match(line, rect, key, hints):
    r = line.rect
    dx = min(r.x1, rect.x1) - max(r.x0, rect.x0)
    dy = min(r.y1, rect.y1) - max(r.y0, rect.y0)
    if dx <= 0 or dy <= 0:
        return None
    # Fonts frequently extend above/below the visible ink. A slight overlap
    # with the next row cannot make it an owner. A small, tight heading box
    # may legitimately be shorter than the font's reported bounding box.
    xfit = dx / r.width
    yfit = dy / min(r.height, rect.height)
    center = (r.tl + r.br) / 2
    hinted = any(h.contains(center) or h.intersects(r) and
                 abs((h.y0 + h.y1)/2 - center.y) < .35*r.height for h in hints.get(key, ()))
    if not hinted and (xfit < .55 or yfit < .55):
        return None
    return (hinted, rect.contains(center), round(xfit * yfit, 2), -rect.get_area())


def _recover_margin_content(page, boxes, stats):
    """A layout 'footer' may actually be the final lines of a column."""
    headings = [b for b in boxes if b.get('boxclass') in {'section-header', 'text', 'title'}
                and REFERENCE_HEADING.fullmatch(' '.join(l.text for l in b['source_lines']))]
    body = [b for b in boxes if b.get('boxclass') in {'text', 'list-item', 'abstract'}
            and len(b['source_lines']) >= 2]
    for box in boxes:
        lines = box['source_lines']
        if not lines or box.get('boxclass') not in MARGINS:
            continue
        # Preprint stamps often run vertically along the side of the sheet.
        # On such a stamp, distance from the top/bottom is not evidence of
        # a false footer. Test the native glyph direction before PDF rotation.
        if all(l.vertical for l in lines) and (
                max(l.rect.x1 for l in lines) < .10*page.rect.width or
                min(l.rect.x0 for l in lines) > .90*page.rect.width):
            continue
        text = ' '.join(l.text for l in lines)
        # Repeated, physically confirmed running lines have already been removed.
        # A numbered entry just below a reference heading belongs in that section.
        ref = REFERENCE_ENTRY.match(text) and any(
            0 <= box['y0']-h['y1'] < .08*page.rect.height
            and min(h['x1'],box['x1']) > max(h['x0'],box['x0']) for h in headings)
        # Another column's body occupies the same vertical band. Require a
        # printed sentence as well; short labels and isolated folios stay out.
        middle = (box['y0']+box['y1'])/2
        # Sparse slides and rotated sheets can have their only sentence
        # labelled as a footer at the very top (or the reverse).
        wrong_edge = ((box['boxclass'] == 'page-footer' and middle < .65*page.rect.height
                       or box['boxclass'] == 'page-header' and middle > .35*page.rect.height)
                      and len(text) >= 15 and any(c.isalpha() for c in text))
        aligned_prose = (len(lines) >= 2 and len(text) >= 80 and
                         re.search(r'[.!?。？！](?:[)\]”’"]|\s|$)', text) and
                         any(b['y0'] <= middle <= b['y1'] and
                             (b['x1'] <= box['x0'] or box['x1'] <= b['x0']) for b in body))
        if ref or aligned_prose or wrong_edge:
            kept = [l for l in lines if not re.fullmatch(r'(?:page\s+)?\d{1,5}', l.text, re.I)]
            if kept:
                box.update(boxclass='reference' if ref else 'text', source_lines=kept, uncertain_margin=True)
                stats['text'] += len(kept)
                stats['margin'] -= len(kept)


def _attach_formula_edges(boxes, missing, stats):
    """Include protruding operator glyphs in a unique formula's original crop."""
    formulas = [b for b in boxes if b.get('boxclass') == 'formula' and b['source_lines']]
    if not formulas or not missing:
        return missing
    candidates = defaultdict(list)
    for orphan in missing:
        line = orphan['source_lines'][0]
        r = line.rect
        if line.vertical or not re.fullmatch(r'[\[\]()∑∏∫]', line.text):
            continue
        # Require real ink overlap and containment in the same column. Use
        # the original boxes for every test so a crop cannot grow recursively.
        owners = [i for i, b in enumerate(formulas)
                  if b['x0'] <= r.x0 and r.x1 <= b['x1']
                  and r.height <= b['y1'] - b['y0']
                  and min(b['y1'], r.y1) - max(b['y0'], r.y0) >= .25 * r.height]
        if len(owners) == 1:
            candidates[owners[0]].append(line)
    attached = set()
    pairs = {'[': ']', ']': '[', '(': ')', ')': '('}
    for i, lines in candidates.items():
        box = formulas[i]
        row = lines + box['source_lines']
        for line in lines:
            r = line.rect
            if line.text in pairs and not any(
                    other.text == pairs[line.text]
                    and (r.x1 <= other.rect.x0 if line.text in '[(' else r.x0 >= other.rect.x1)
                    and abs(r.y0 - other.rect.y0) <= .35 * r.height for other in row):
                continue
            box['y0'] = min(box['y0'], r.y0)
            box['y1'] = max(box['y1'], r.y1)
            box['source_lines'].append(line)
            attached.add(line.id)
        box['source_lines'].sort(key=lambda l: tuple(map(int, l.id.split('.'))))
    stats['recovered'] -= len(attached)
    stats['visual'] += len(attached)
    return [b for b in missing if b['source_lines'][0].id not in attached]


def assign_lines(page, boxes, margins=()):
    """Return owned boxes, any recovered lines, and checkable page counts.

    Original native stream order is retained inside each layout region. Image,
    equation and table areas own their text too, preventing their labels from
    being recovered a second time as body paragraphs.
    """
    boxes = [dict(b, source_lines=[]) for b in boxes]
    regions = [(pymupdf.Rect(*(b[k] for k in ('x0', 'y0', 'x1', 'y1'))), _line_hints(b))
               for b in boxes]
    seen, missing = defaultdict(list), []
    stats = dict(native=0, text=0, visual=0, margin=0, recovered=0,
                 duplicate_layers=0, multiple_candidates=0)
    for line in _physical_lines(page):
        stats['native'] += 1
        r, key = line.rect, _compact(line.text)
        # Some generators paint identical text twice to simulate bold. Require
        # coincident coordinates as well as the same glyphs; repeated sentences
        # and page/column labels elsewhere in the document remain independent.
        if any(max(abs(a-b) for a, b in zip(r, old)) < .55 for old in seen[key]):
            stats['duplicate_layers'] += 1
            continue
        seen[key].append(r)
        if any(_compact(m.text).casefold() == key.casefold() and
               m.rect.contains((r.tl+r.br)/2) for m in margins):
            stats['margin'] += 1
            continue
        candidates = []
        for i, (rect, hints) in enumerate(regions):
            score = _match(line, rect, key, hints)
            if score is not None:
                candidates.append((score, -i))
        if not candidates:
            missing.append(dict(zip(('x0', 'y0', 'x1', 'y1'), r),
                                boxclass='text', source_lines=[line], recovered=True))
            stats['recovered'] += 1
            continue
        if len(candidates) > 1:
            stats['multiple_candidates'] += 1
        owner = boxes[-max(candidates)[1]]
        owner['source_lines'].append(line)
        label = owner.get('boxclass', 'text')
        stats['margin' if label in MARGINS else 'visual' if label in VISUAL else 'text'] += 1
    missing = _attach_formula_edges(boxes, missing, stats)
    _recover_margin_content(page, boxes, stats)
    return boxes, missing, stats
