"""Compare a saved native parse to the physical text in its source PDF.

Run against independently selected papers without adding the PDFs to the repo:

    python tests/native_corpus_audit.py paper.pdf new/document.json --baseline old/document.json

The probe uses long source lines unique in the selected pages. It measures
visible, searchable text and its page regions; it cannot score image-only
figures, mathematical equivalence, or the semantic role of a paragraph.
Newly missing, repeated or misplaced probes need inspection against the PDF.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import html
import json
from pathlib import Path
import re
import unicodedata

import pymupdf


def normalized(text):
    return ''.join(c for c in unicodedata.normalize('NFKC', text).casefold() if c.isalnum())


def source_lines(pdf, pages):
    candidates = []
    streams = {}
    for number in pages:
        page = pdf[number - 1]
        stream = []
        for block in page.get_text('dict', flags=pymupdf.TEXTFLAGS_TEXT)['blocks']:
            for line in block.get('lines', []):
                text = ''.join(s['text'] for s in line['spans']).strip()
                key = normalized(text)
                stream.append(key)
                if len(key) < 24 or (len(text.split()) < 5 and
                                     len(re.findall(r'[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]', text)) < 12):
                    continue
                rect = pymupdf.Rect(line['bbox']) * page.rotation_matrix
                x = (rect.x0 + rect.x1) / (2 * page.rect.width)
                y = (rect.y0 + rect.y1) / (2 * page.rect.height)
                if .055 < y < .94:
                    candidates.append((key, number, x, y, text))
        streams[number] = ''.join(stream)
    frequencies = Counter(entry[0] for entry in candidates)
    # Two physically different paragraphs can quote the same passage with
    # different line breaks. Such substrings cannot establish duplication.
    return {key: (n, x, y, text) for key, n, x, y, text in candidates
            if frequencies[key] == 1 and streams[n].count(key) == 1}


def text_for_block(block):
    content = block['content']
    if content.get('text'):
        text = content['text']
        # Use the source glyphs only for inline formulas actually present in
        # the visible text. A new correct LaTeX rendering is not a missing line.
        for formula in content.get('inline_math', []):
            if formula.get('latex') and formula.get('text'):
                text = text.replace('$' + formula['latex'] + '$', formula['text'], 1)
        return normalized(text)
    if content.get('html'):
        return normalized(html.unescape(re.sub(r'<[^>]+>', ' ', content['html'])))
    return ''


def valid_box(box):
    return len(box) == 4 and all(0 <= v <= 1 for v in box) and box[0] < box[2] and box[1] < box[3]


def check(ir, directory, probes):
    pages = {p['number'] for p in ir['pages']}
    texts = defaultdict(list)
    crops = defaultdict(list)
    errors = []
    seen = set()
    previews = []
    for block in ir['blocks']:
        bid = block['id']
        if bid in seen:
            errors.append(f'{bid}: duplicate block ID')
        seen.add(bid)
        if block['page'] not in pages or not valid_box(block['bbox']):
            errors.append(f'{bid}: invalid primary region')
        if block['layout_label'] == 'page-preview':
            previews.append(block['page'])
        asset = block['content'].get('image_path')
        if asset and not (directory / asset).is_file():
            errors.append(f'{bid}: missing image')
        elif asset and valid_box(block['bbox']):
            crops[block['page']].append(block['bbox'])
        regions = block['source'].get('regions') or [{'page': block['page'], 'bbox': block['bbox']}]
        by_page = defaultdict(list)
        for region in regions:
            if region['page'] not in pages or not valid_box(region['bbox']):
                errors.append(f'{bid}: invalid source region')
                continue
            by_page[region['page']].append(region['bbox'])
        text = text_for_block(block)
        if text:
            for page, boxes in by_page.items():
                texts[page].append((text, boxes))
    for block in ir['blocks']:
        if block.get('anchor_id') and block['anchor_id'] not in seen:
            errors.append(f"{block['id']}: caption or note targets a missing block")

    counts, anchored = {}, set()
    for key, (page, x, y, _) in probes.items():
        counts[key] = 0
        for text, boxes in texts[page]:
            hits = text.count(key)
            if hits:
                counts[key] += hits
                if any(x0 - .005 <= x <= x1 + .005 and y0 - .005 <= y <= y1 + .005
                       for x0, y0, x1, y1 in boxes):
                    anchored.add(key)
    in_crop = {key for key, (page, x, y, _) in probes.items() if counts[key] == 0 and
               any(a <= x <= c and b <= y <= d for a, b, c, d in crops[page])}
    return counts, anchored, errors, sorted(set(previews)), in_crop


def groups(result):
    counts, anchored = result[:2]
    return {
        'missing': {key for key, count in counts.items() if count == 0},
        'repeated': {key for key, count in counts.items() if count > 1},
        'outside_anchor': {key for key, count in counts.items() if count and key not in anchored},
    }


def compare(pdf_path, ir_path, baseline_path=None, details=False):
    def load(path):
        return json.loads(path.read_text(encoding='utf-8'))

    ir = load(ir_path)
    pages = [p['number'] for p in ir['pages']]
    with pymupdf.open(pdf_path) as pdf:
        probes = source_lines(pdf, pages)
    current = check(ir, ir_path.parent, probes)
    current_groups = groups(current)
    report = {'pages': len(pages), 'unique_source_lines_probed': len(probes),
              **{name: len(keys) for name, keys in current_groups.items()},
              'invalid_blocks': current[2], 'preview_pages': current[3],
              'missing_inside_saved_crops': len(current[4])}
    ownership = ir['document'].get('parser', {}).get('coordinate_audit')
    if ownership is not None:
        audits = {int(number): entry for number, entry in ownership['pages'].items()
                  if 'missing_ids' in entry and 'duplicate_ids' in entry}
        audited = audits.values()
        report['source_id_audited_pages'] = len(audited)
        report['unaudited_pages'] = sorted(set(pages) - set(audits) - set(current[3]))
        report['missing_source_ids'] = sum(len(page['missing_ids']) for page in audited)
        report['duplicate_source_ids'] = sum(len(page['duplicate_ids']) for page in audited)
    if baseline_path is not None:
        baseline = load(baseline_path)
        if [p['number'] for p in baseline['pages']] != pages:
            raise ValueError('Baseline and current parse must cover exactly the same PDF pages')
        base_groups = groups(check(baseline, baseline_path.parent, probes))
        for name in current_groups:
            introduced = current_groups[name] - base_groups[name]
            resolved = base_groups[name] - current_groups[name]
            report[name + '_introduced'] = len(introduced)
            report[name + '_resolved'] = len(resolved)
            if details:
                report[name + '_introduced_lines'] = [
                    {'page': probes[key][0], 'line': probes[key][3]} for key in sorted(introduced)]
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('pdf', type=Path)
    parser.add_argument('parse', type=Path, help='saved DocumentIR JSON, beside its assets directory')
    parser.add_argument('--baseline', type=Path)
    parser.add_argument('--details', action='store_true')
    args = parser.parse_args()
    report = compare(args.pdf, args.parse, args.baseline, args.details)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    findings = ('invalid_blocks', 'preview_pages', 'unaudited_pages', 'missing_source_ids',
                'duplicate_source_ids', 'missing_introduced', 'repeated_introduced', 'outside_anchor_introduced')
    raise SystemExit(int(any(report.get(key) for key in findings)))
