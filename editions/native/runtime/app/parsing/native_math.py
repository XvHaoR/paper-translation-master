"""Recover inline TeX from PDF glyphs while retaining the exact source text."""
import re
import unicodedata
from itertools import groupby

import pymupdf


MATH_FONT = re.compile(r'cmmi|cmsy|cmex|ms[ab]m|math|symbol|mt.?extra', re.I)
GREEK = dict(zip('αβγδεζηθικλμνξοπρστυφχψωΓΔΘΛΞΠΣΥΦΨΩϵϑϕϖ',
                 ('alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi o pi rho '
                  'sigma tau upsilon phi chi psi omega Gamma Delta Theta Lambda Xi Pi Sigma Upsilon Phi '
                  'Psi Omega varepsilon vartheta varphi varpi').split()))
SYMBOL = dict(zip('∈∉×±∓≤≥≠≈≡→←↔⊂⊆⊃⊇∪∩∞∂∇∑∏∫⊗⊕·⋅∥∀∃∼∝∅',
                  ('in notin times pm mp leq geq neq approx equiv to leftarrow leftrightarrow subset '
                   'subseteq supset supseteq cup cap infty partial nabla sum prod int otimes oplus '
                   'cdot cdot parallel forall exists sim propto emptyset').split()))
SYMBOL.update({'⊤': 'top', '⊥': 'perp'})
SCRIPTS = {c: '^' for c in '⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿⁱ'} | {c: '_' for c in '₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑₕᵢⱼₖₗₘₙₒₚᵣₛₜᵤᵥₓ'}
BLACKBOARD = {'ℂ':'C', 'ℍ':'H', 'ℕ':'N', 'ℙ':'P', 'ℚ':'Q', 'ℝ':'R', 'ℤ':'Z'}


def _glyph(c):
    if c in SYMBOL:
        return '\\' + SYMBOL[c] + ' '
    if c in GREEK:
        return 'o' if c == 'ο' else '\\' + GREEK[c] + ' '
    if c in BLACKBOARD:
        return r'\mathbb{' + BLACKBOARD[c] + '}'
    if c == '−':
        return '-'
    if c in '<>':
        return r'\lt ' if c == '<' else r'\gt '
    if c.isascii() and (c.isalnum() or c in '=+-/()[]|,.!'):
        return c
    if 0x1D400 <= ord(c) <= 0x1D7FF:
        base = unicodedata.normalize('NFKD', c)
        if len(base) == 1 and base != c:
            converted = _glyph(base)
            name = unicodedata.name(c, '')
            if converted and ('DOUBLE-STRUCK' in name or 'BOLD' in name):
                return (r'\mathbb{' if 'DOUBLE-STRUCK' in name else r'\boldsymbol{') + converted.strip() + '}'
            return converted
    return None


def _tex(span, script=False):
    text = span['text'].strip()
    if script and len(text) > 1 and text.isascii() and text.isalpha() and not span['flags'] & 2:
        return r'\mathrm{' + text + '}'
    if 'msbm' in span['font'].lower() and text in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ' and len(text) == 1:
        return r'\mathbb{' + text + '}'
    parts = []
    for match in re.finditer(r'[⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿⁱ]+|[₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑₕᵢⱼₖₗₘₙₒₚᵣₛₜᵤᵥₓ]+|.', text):
        token = match[0]
        if token[0] in SCRIPTS:
            parts.append(SCRIPTS[token[0]] + '{' + unicodedata.normalize('NFKC',token).replace('−','-') + '}')
        elif token.isspace():
            parts.append(' ')
        else:
            value = _glyph(token)
            if value is None:
                return None
            parts.append(value)
    value = ''.join(parts)
    if len(text) == 1 and text.isascii() and text.isalpha() and span['flags'] & 16:
        return r'\mathbf{' + value + '}'
    return value


def _signal(span):
    text = span['text'].strip()
    # Some PDF writers coalesce a whole sentence and a Unicode symbol in one
    # font span. Turning the entire sentence into TeX would hide it from the
    # translator. Keep mixed prose readable when the math has no separate box.
    if len(re.findall(r'\b[A-Za-z]{3,}\b', text)) >= 2 and re.search(r'[A-Za-z]\s+[A-Za-z]', text):
        return False
    return bool(MATH_FONT.search(span['font']) or any(
        c in GREEK or c in SYMBOL or c in BLACKBOARD or c in SCRIPTS or 0x1D400 <= ord(c) <= 0x1D7FF
        for c in text))


def _base(span):
    text = span['text'].strip()
    return _tex(span) is not None and (_signal(span) or len(text) == 1 and text.isalnum())


def _level(span, parent):
    ratio = span['size'] / max(parent['size'], .01)
    delta = (span['origin'][1] - parent['origin'][1]) / max(parent['size'], .01)
    if .88 <= ratio <= 1.14 and abs(delta) <= .11:
        return 'same'
    if .45 <= ratio <= .88 and .08 <= abs(delta) <= .85:
        return '_' if delta > 0 else '^'
    return None


def _sequence(spans, start, depth=0):
    # A subscript within an exponent gets its own baseline. Sibling super- and
    # subscripts return to their common base before the next atom is read.
    base = spans[start]
    parts = [_tex(base, depth > 0)]
    scripts = set()
    pos = start+1
    while pos < len(spans):
        span = spans[pos]
        relation = _level(span, base)
        if relation == 'same':
            parts.append(_tex(span, depth > 0))
            scripts.clear()
            pos += 1
        elif relation and depth < 3 and relation not in scripts:
            value, pos = _sequence(spans, pos, depth+1)
            parts[-1] = parts[-1].rstrip() + relation + '{' + value.rstrip() + '}'
            scripts.add(relation)
        else:
            break
    return ''.join(parts), pos


def _runs(line):
    if line.get('dir', (1,0))[0] < .99:
        return []
    spans = [s for s in line['spans'] if s['text'].strip()]
    offsets = [0]
    for s in spans:
        offsets.append(offsets[-1] + len(''.join(s['text'].split())))
    result = []
    i = 0
    while i < len(spans):
        base = spans[i]
        i += 1
        if not _base(base):
            continue
        start = i-1
        while i < len(spans):
            s = spans[i]
            gap = (s['bbox'][0] - spans[i-1]['bbox'][2]) / max(.01,base['size'])
            text = s['text'].strip()
            small = s['size'] <= .88*base['size'] and _tex(s, True) is not None
            if not -.22 <= gap <= .85 or not (_base(s) or small or text in ('=', '+', '-', '/', '(', ')')):
                break
            # A standalone prose article/pronoun is not part of the preceding
            # expression unless it is typeset as math or carries a script.
            if (not small and gap > .12 and
                    (not _signal(s) and text in ('a','I')
                     or not _signal(base) and base['text'].strip() in ('a','I') and i == start+1)):
                break
            i += 1
        run = spans[start:i]
        if not any(_signal(s) for s in run) and not (len(run)>1 and base['flags'] & 2
                                                     and _level(run[1],base) in ('_','^')):
            continue
        tex, end = _sequence(run, 0)
        if end != len(run):
            continue
        box = pymupdf.Rect(run[0]['bbox'])
        for s in run[1:]:
            box |= s['bbox']
        result.append((offsets[start], offsets[i], tex.strip(), box))
    return result


def page_formulas(page):
    """Index physical lines once. Match a complete line before replacing any glyphs."""
    lines = []
    data = page.get_text('dict', flags=pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES)
    for block in data['blocks']:
        for line in block.get('lines', []):
            runs = _runs(line)
            if runs:
                compact = ''.join(''.join(s['text'] for s in line['spans']).split())
                lines.append((pymupdf.Rect(line['bbox']), compact, runs))
    return lines


_WORDS = re.compile(r'[^\W\d_]+', re.UNICODE)
_CONNECTIVES = set('a an the for of by from into with between through and or that these this each '
                   'where which when as are is was were we our denotes represents defined gives '
                   'le la les de des du dans et une un est der die das den dem von mit ist und '
                   'que los las para con el en del se da do os para são'.split())


def _prose_line(line):
    """Recognize a clause in text fonts, including sentences with inline notation."""
    plain = ''.join(s['text'] if not MATH_FONT.search(s['font']) else ' ' for s in line['spans'])
    words = [w.casefold() for w in _WORDS.findall(plain)]
    if re.search(r'[\u3400-\u9fff]{7,}', plain) and re.search(r'[，。；：]', plain):
        return True
    return (len(words) >= 4 and sum(len(w) >= 3 for w in words) >= 2
            and sum(len(w) for w in words if len(w)>1) >= 16
            and bool(_CONNECTIVES.intersection(words)) and not re.search(r'[\x00-\x08]',plain))


def equation_regions(page, rect):
    """Split an equation detector box at a physical boundary between math and prose.

    MuPDF can report a fraction, radical, equation number, or a fragment of
    body text as separate lines. Keep fragments on the same visual row together.
    Preserve the original crop when the rows cannot be separated reliably.
    """
    # Extract the full width of each row so a stray fragment of text from a
    # neighbouring paragraph cannot be recovered twice as equation prose.
    band = pymupdf.Rect(page.rect.x0, rect.y0-.7, page.rect.x1, rect.y1+.7)
    data = page.get_text('dict', clip=band & page.rect,
                         flags=pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES)
    lines = [line for block in data['blocks'] for line in block.get('lines', [])
             if rect.x0 < line['bbox'][2] and line['bbox'][0] < rect.x1
             and any(s['text'].strip() for s in line['spans'])]
    if not lines or any(line['dir'][0] < .99 for line in lines):
        return []
    boxes = [pymupdf.Rect(line['bbox']) for line in lines]
    centers = [(box.y0+box.y1)/2 for box in boxes]
    sizes = [max(s['size'] for s in line['spans']) for line in lines]
    if any(box.x0 < rect.x0 - .6*size or box.x1 > rect.x1 + .6*size
           for box,size in zip(boxes,sizes)):
        return []
    anchors = [i for i,line in enumerate(lines) if _prose_line(line)]
    if not anchors:
        return []
    text = [''.join(s['text'] for s in line['spans']) for line in lines]
    # Piecewise expressions can carry prose conditions beside an equation.
    # A separate mathematical expression on the same row vetoes that text row.
    anchors = [i for i in anchors if not any(j != i and (
                   re.search(r'[=≔≡≤≥∑∏∫]', candidate) or re.fullmatch(r'\s*\(\d+[a-z]?\)\s*',candidate))
               and abs(centers[i]-centers[j]) <= sizes[i]
               for j,candidate in enumerate(text))]
    if not any(boxes[i].x0-rect.x0 <= max(1.8*sizes[i], .1*rect.width) for i in anchors):
        return []
    def role(i):
        nearest = min(anchors,key=lambda j: abs(centers[i]-centers[j]))
        distance = abs(centers[i]-centers[nearest]) / max(.01,sizes[nearest])
        if distance < .75:
            return 'text'
        if (distance < 1.9 and abs(boxes[i].x0-boxes[nearest].x0) < sizes[i]*1.5
                and len(_WORDS.findall(text[i])) >= 2 and re.search(r'[.!?。！？]\s*$',text[i])):
            return 'text'
        return 'formula'
    groups = [(kind,sorted(indices)) for kind,indices in
              groupby(sorted(range(len(lines)),key=centers.__getitem__),role)]
    edges = [rect.y0]
    for (_,above),(_,below) in zip(groups,groups[1:]):
        bottom = max(boxes[i].y1 for i in above)
        top = min(boxes[i].y0 for i in below)
        if bottom > top + 1:
            return []
        edges.append((bottom+top)/2)
    edges.append(rect.y1)
    regions = []
    for (kind,indices),top,bottom in zip(groups,edges,edges[1:]):
        if top >= bottom:
            return []
        piece = pymupdf.Rect(rect.x0,top,rect.x1,bottom)
        if kind == 'text':
            # Blank bands inside a formula box can contain outlined or raster
            # equations which have no text glyphs. Do not discard those bands.
            first_ink = min(boxes[i].y0 for i in indices)
            last_ink = max(boxes[i].y1 for i in indices)
            for band in (pymupdf.Rect(piece.x0,top,piece.x1,first_ink),
                         pymupdf.Rect(piece.x0,last_ink,piece.x1,bottom)):
                if band.height > max(sizes[i] for i in indices) and any(
                        k in ('fill-path','stroke-path','fill-image','fill-shade') and
                        band.contains(pymupdf.Rect(bounds)) for k,bounds in page.get_bboxlog()):
                    return []
        raw = '\n'.join(text[i] for i in indices)
        regions.append((kind, piece, raw))
    return regions


def mark_formulas(raw, clip, lines, page, block_id):
    positions = [i for i,c in enumerate(raw) if not c.isspace()]
    compact = ''.join(raw[i] for i in positions)
    edits = []
    for box, line, runs in lines:
        if not clip.intersects(box):
            continue
        at = compact.find(line)
        if at < 0 or compact.find(line, at+1) >= 0:
            continue
        for start,end,tex,bbox in runs:
            if clip.contains((bbox.tl+bbox.br)/2):
                edits.append((positions[at+start],positions[at+end-1]+1,tex,bbox))
    parts, evidence, last = [], [], 0
    for start,end,tex,bbox in sorted(edits, key=lambda e:e[0]):
        if start < last:
            continue
        parts.extend((raw[last:start], '$'+tex+'$'))
        coords = [max(0.,min(1.,v/s)) for v,s in zip(bbox,(page.rect.width,page.rect.height)*2)]
        evidence.append({'id': f'{block_id}-m{len(evidence)+1}', 'page': page.number+1,
                         'bbox': coords, 'text': raw[start:end], 'latex': tex})
        last = end
    return ''.join(parts)+raw[last:], evidence
