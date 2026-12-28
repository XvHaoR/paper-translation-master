import pymupdf
import pytest

from app.parsing.auto_pdf import _blocks_for_box
from app.parsing.native_math import page_formulas
from app.services.translator import build_units


def parse_box(page, tmp_path, coords):
    box = dict(zip(('x0','y0','x1','y1'),coords), boxclass='formula')
    return list(_blocks_for_box(page, box, tmp_path, 8, formulas=page_formulas(page)))


@pytest.mark.parametrize('prose_first',[False, True])
def test_separate_explanation_and_formula(prose_first, tmp_path):
    with pymupdf.open() as doc:
        page = doc.new_page(width=450,height=300)
        y_formula, y_prose = (125,75) if prose_first else (75,108)
        page.insert_text((50,y_formula),'f(x) = log(x) + exp(x)',fontsize=11)
        page.insert_text((352,y_formula),'(7)',fontsize=11)
        page.insert_text((50,y_prose),'The score measures the difference between the two inputs.',fontsize=10)
        page.insert_text((50,y_prose+12),'Each estimate is then normalized.',fontsize=10)
        blocks = parse_box(page,tmp_path,(49,57,380,max(y_formula,y_prose+12)+4))
    assert [b.id for b in blocks] == ['p001-b008','p001-b008-part2']
    assert [b.type.value for b in blocks] == (['paragraph','equation_block'] if prose_first else ['equation_block','paragraph'])
    formula = next(b for b in blocks if b.type=='equation_block')
    body = next(b for b in blocks if b.type=='paragraph')
    assert (tmp_path/formula.content.image_path).is_file() and '(7)' in formula.source.text
    assert 'score' not in formula.source.text and '(7)' not in body.content.text
    assert body.content.text.startswith('The score measures') and body.content.text.endswith('normalized.')
    assert blocks[0].bbox[3] <= blocks[1].bbox[1]
    assert all(b.source.regions[0]['bbox']==b.bbox for b in blocks)
    units = build_units([b.model_dump(mode='json') for b in blocks])
    assert len(units)==1 and units[0]['block_ids']==[body.id]


def test_pure_prose_mislabelled_as_display_equation(tmp_path):
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((25,85),'Each variable describes one of the observed measurements.')
        blocks = parse_box(page,tmp_path,(22,70,355,90))
    assert len(blocks)==1 and blocks[0].type=='paragraph' and blocks[0].id=='p001-b008'


def test_piecewise_conditions_remain_inside_equation(tmp_path):
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((26,100),'f(t) =')
        page.insert_text((93,89),'x,')
        page.insert_text((145,89),'when the target is present,')
        page.insert_text((93,110),'0,')
        page.insert_text((145,110),'when the target is absent.')
        page.insert_text((340,100),'(8)')
        blocks = parse_box(page,tmp_path,(24,73,367,115))
    assert len(blocks)==1 and blocks[0].type=='equation_block'


def test_clipped_text_from_neighbouring_block_is_not_recovered_twice(tmp_path):
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((130,74),'F = f(x)')
        page.insert_text((30,95),'The result of this calculation is shown in the following equation.')
        page.insert_text((120,113),'G = g(x)')
        blocks = parse_box(page,tmp_path,(105,57,380,119))
    assert len(blocks)==1 and blocks[0].type=='equation_block'
