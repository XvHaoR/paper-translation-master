from pathlib import Path

import pymupdf
import pytest

from app.parsing.auto_pdf import _block, _insert_missing, join_lines, parse_document
from app.parsing.line_ownership import assign_lines
from app.parsing.running_margins import running_margins


def bounds(rect, label='text'):
    return dict(zip(('x0', 'y0', 'x1', 'y1'), rect), boxclass=label)


def texts(box):
    return [line.text for line in box['source_lines']]


def test_adjacent_ink_and_repeated_sentence_at_different_positions():
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((42, 60), 'Previous paragraph.', fontsize=10)
        for y in (73, 110):
            page.insert_text((42, y), 'Repeated sentence.', fontsize=10)
        a, b = page.search_for('Repeated sentence.')
        first = page.search_for('Previous paragraph.')[0]
        boxes = [bounds(first | pymupdf.Rect(a.x0,a.y0,a.x1,a.y0+5)),
                 bounds(a), bounds(b)]
        result, missing, stats = assign_lines(page, boxes)
        assert not missing
        assert [texts(box) for box in result] == [
            ['Previous paragraph.'], ['Repeated sentence.'], ['Repeated sentence.']]
        assert stats['text'] == 3
        block = _block(page, result[1], Path('.'), 1)
        evidence, = block.source.regions[0]['lines']
        assert evidence['text'] == block.content.text
        assert evidence['bbox'][1] < 73/page.rect.height < evidence['bbox'][3]


def test_unowned_printed_character_is_restored_once_in_its_column():
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((45, 80), 'Left column.')
        page.insert_text((320, 65), 'B')
        page.insert_text((320, 85), 'Right column.')
        boxes = [bounds(page.search_for(s)[0]) for s in ('Left column.', 'Right column.')]
        result, missing, stats = assign_lines(page, boxes)
        assert stats['recovered'] == 1
        assert [texts(b) for b in _insert_missing(result, missing)] == [
            ['Left column.'], ['B'], ['Right column.']]
        assert _block(page, missing[0], Path('.'), 3).quality.needs_review


def test_visual_header_and_simultaneous_owners_are_accounted_once():
    with pymupdf.open() as doc:
        page = doc.new_page()
        words = ('Legend', 'Journal', 'Complete text')
        for i, value in enumerate(words):
            page.insert_text((40, 30+30*i), value)
        a, b, c = [page.search_for(word)[0] for word in words]
        owned, missing, stats = assign_lines(page, [
            bounds(a, 'picture'), bounds(b, 'page-header'), bounds(c), bounds(c, 'section-header')])
        assert not missing
        assert stats == dict(native=3, visual=1, margin=1, text=1, recovered=0,
                             duplicate_layers=0, multiple_candidates=1)
        assert sum(texts(x).count('Complete text') for x in owned) == 1


def test_coincident_duplicate_layers_preserve_another_printed_occurrence():
    with pymupdf.open() as doc:
        page = doc.new_page()
        for y in (70, 70, 95):
            page.insert_text((30, y), 'A single run.')
        owned, missing, stats = assign_lines(page, [bounds(page.rect)])
        assert not missing and stats['duplicate_layers'] == 1
        assert texts(owned[0]) == ['A single run.', 'A single run.']


@pytest.mark.skipif(not hasattr(pymupdf.Document, 'to_json'), reason='requires layout')
def test_final_source_coverage_rotation_and_scanned_page_are_distinguished(tmp_path):
    source = tmp_path/'rotated-and-scanned.pdf'
    with pymupdf.open() as doc:
        page = doc.new_page(width=500,height=700)
        page.insert_text((40,100), 'A sentence on the rotated page.')
        raster = page.get_pixmap().tobytes('png')
        page.set_rotation(90)
        scan = doc.new_page(width=500,height=700)
        scan.insert_image(scan.rect,stream=raster)
        doc.save(source)
    ir, _ = parse_document(source,tmp_path,'rotated',[1,2])
    audit = ir.document.parser['coordinate_audit']
    assert audit['preview_pages'] == [2] and set(audit['pages']) == {'1'}
    assert audit['pages']['1']['retained'] == 1
    assert not audit['pages']['1']['missing_ids'] and not audit['pages']['1']['duplicate_ids']
    region = ir.blocks[0].source.regions[0]['lines'][0]
    assert region['bbox'][0] > .7 and region['bbox'][1] < .1


def test_wide_whitespace_gutter_is_split_with_real_ink_bounds():
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((40, 80), 'First column.               Second column.', fontsize=10)
        boxes = [bounds(page.search_for(s)[0]) for s in ('First column.', 'Second column.')]
        owned, missing, stats = assign_lines(page, boxes)
        assert not missing and stats['text'] == 2
        assert [texts(box) for box in owned] == [['First column.'], ['Second column.']]


def test_padded_running_headers_keep_separate_ink_bounds():
    with pymupdf.open() as doc:
        for i in range(5):
            page = doc.new_page(width=500,height=800)
            page.insert_text((30,38), 'A. Author et al.'+' '*150, fontsize=8)
            page.insert_text((310,38), 'Journal and volume', fontsize=8)
            page.insert_text((30,80), f'Body paragraph {i}.', fontsize=11)
        margins = running_margins(doc, [2])[2]
        assert {m.text for m in margins} == {'a. author et al.', 'journal and volume'}
        owned, missing, stats = assign_lines(doc[1], [bounds(doc[1].rect)], margins)
        assert stats['margin'] == 2 and not missing
        assert texts(owned[0]) == ['Body paragraph 1.']


def test_footer_with_reference_below_heading_preserves_all_lines_but_folio():
    with pymupdf.open() as doc:
        page = doc.new_page(width=500, height=700)
        values = ['References', '[1] A. Example, Article on', 'plant disease (2025).', '17']
        for text, y in zip(values, (605, 625, 637, 673)):
            page.insert_text((280,y), text, fontsize=9)
        head, start, end, folio = [page.search_for(s)[0] for s in values]
        owned, missing, stats = assign_lines(page, [
            bounds(head,'section-header'), bounds(start | end,'page-footer'), bounds(folio,'page-footer')])
        assert not missing and stats['margin'] == 1 and stats['text'] == 3
        assert owned[1]['boxclass'] == 'reference' and texts(owned[1]) == values[1:3]
        assert _block(page, owned[1], Path('.'), 1).quality.needs_review


def test_vertical_side_stamp_remains_outside_body_prose():
    with pymupdf.open() as doc:
        page = doc.new_page(width=500,height=700)
        page.insert_text((30,440), 'Submission copy 2026-01-01', rotate=90)
        page.insert_text((75,200), 'This paragraph remains readable.')
        stamp = page.search_for('Submission copy 2026-01-01')[0]
        paragraph = page.search_for('This paragraph remains readable.')[0]
        owned, missing, stats = assign_lines(page,[bounds(stamp,'page-footer'),bounds(paragraph)])
        assert not missing and stats['margin'] == 1 and stats['text'] == 1
        assert owned[0]['boxclass'] == 'page-footer'


def test_discretionary_hyphen_and_true_word_spaces():
    assert join_lines('agricul\xad\ntural applications') == 'agricultural applications'
    assert join_lines('two\nwords') == 'two words'
    assert join_lines('field-\nready', {'field-ready': 1}) == 'field-ready'
