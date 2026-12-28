import pymupdf
import pytest

from app.models.ir import Block, BlockContent, BlockType, SourceInfo
from app.parsing.running_margins import running_margins, exclude_running_text
from app.parsing.reading_flow import reconstruct


def layout_box(rect, kind):
    return dict(zip(('x0','y0','x1','y1'),rect), boxclass=kind)


def test_partial_page_uses_neighbouring_pages_and_preserves_body_and_title():
    with pymupdf.open() as doc:
        for number in range(1, 8):
            page = doc.new_page(width=500, height=800)
            x = 50 if number % 2 else 340
            page.insert_text((x,40), 'Example et al.', fontsize=9)
            page.insert_text((50,72), f'Body text on sheet {number}.', fontsize=11)
            page.insert_text((50,100), 'Example et al.', fontsize=9)
            page.insert_text((240,773), str(number+10), fontsize=9)
        margins = running_margins(doc,[3])[3]
        assert {line.text for line in margins} == {'example et al.', '13'}
        header = next(line for line in margins if line.edge == 'header')
        page = doc[2]
        footer = next(line for line in margins if line.edge == 'footer')
        body = page.search_for('Body text')[0]
        mixed = layout_box([45,header.rect.y0,300,body.y1+.4], 'text')
        boxes = [layout_box(header.rect,'section-header'), layout_box(footer.rect,'text'),
                 layout_box(page.search_for('Example et al.')[-1],'text'), mixed, layout_box(header.rect,'title')]
        clean = exclude_running_text(page, boxes, margins)
        assert [box['boxclass'] for box in clean] == ['page-header','page-footer','text','text','title']
        assert clean[2] == boxes[2] and clean[4] == boxes[4]
        assert clean[3]['y0'] > header.rect.y1 and clean[3]['y0'] < body.y0


def test_one_off_margin_heading_and_repeated_table_rows_are_preserved():
    with pymupdf.open() as doc:
        for i in range(4):
            page = doc.new_page(width=500,height=800)
            page.insert_text((50,39), 'Trial results',fontsize=10)
            page.insert_text((50,50), 'Trial data',fontsize=10)
            page.insert_text((350,39), f'Section {i+1}',fontsize=10)
        assert not running_margins(doc, [1,2,3,4])


@pytest.mark.parametrize(('left','right','joins'), [
    ('The larger coefficient', '(0.025) was used during testing.', True),
    ('The highest level', '(75%) corresponds to the reference.', True),
    ('We set the threshold', '(2e-4) and evaluated the result.', True),
    ('The experiment is complete.', '(0.025) was used in another trial.', False),
    ('The following tasks', '(1) select the first option.', False),
])
def test_parenthetical_value_continues_across_page(left, right, joins):
    blocks = []
    for i,(text,box) in enumerate([(left,[.52,.82,.93,.94]),(right,[.07,.07,.45,.22])],1):
        blocks.append(Block(id=f'b{i}',page=i,type=BlockType.PARAGRAPH,bbox=box,content=BlockContent(text=text),
                            source=SourceInfo(page=i,text=text,regions=[{'page':i,'bbox':box}])))
    result = reconstruct(blocks)
    assert len(result) == (1 if joins else 2)
    if joins:
        assert result[0].content.text == left+' '+right
        assert [r['page'] for r in result[0].source.regions] == [1,2]


@pytest.mark.parametrize(('left','right','figure_box','heading','joins'), [
    ('The first step is costly;', 'the second takes less time.', [.08,.08,.92,.64], False, True),
    ('Results remain uncertain for small', 'or irregular samples.', [.08,.08,.92,.64], False, True),
    ('Results remain uncertain for small', 'or irregular samples.', [.53,.08,.92,.64], False, False),
    ('The first step is costly.', 'the second takes less time.', [.08,.08,.92,.64], False, False),
    ('The first step is costly;', 'the second takes less time.', [.08,.08,.92,.64], True, False),
    ('Results remain uncertain for small', 'or irregular samples.', [.08,.43,.92,.64], False, False),
])
def test_continuation_below_leading_figure(left, right, figure_box, heading, joins):
    def b(ident, page, kind, text, box):
        return Block(id=ident,page=page,type=kind,bbox=box,content=BlockContent(text=text),
                     source=SourceInfo(page=page,text=text,regions=[{'page':page,'bbox':box}]))
    blocks = [b('first',1,BlockType.PARAGRAPH,left,[.52,.82,.93,.94]),
              b('fig',2,BlockType.FIGURE,'',figure_box),
              b('cap',2,BlockType.CAPTION,'Fig. 2. Overview.',[.08,.65,.92,.71])]
    if heading:
        blocks.append(b('head',2,BlockType.HEADING,'4. New section',[.08,.72,.39,.73]))
    blocks.append(b('next',2,BlockType.PARAGRAPH,right,[.07,.74,.47,.82]))
    result = reconstruct(blocks)
    assert ('next' not in [item.id for item in result]) == joins
    if joins:
        assert result[0].content.text == left+' '+right
