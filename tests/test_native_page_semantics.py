"""Layout regressions built from synthetic boxes, glyphs and PDF drawings."""
import pymupdf
import pytest

from app.models.ir import Block, BlockContent, BlockType, SourceInfo
from app.parsing.auto_pdf import _crop
from app.parsing.figure_panels import group_figure_panels
from app.parsing.native_math import _runs, mark_formulas
from app.parsing.reading_flow import reconstruct
from app.rendering.markdown_exporter import render_markdown
from app.services.offline_reader import render_sections
from app.services.translation_export import _safe_html


def block(ident, kind, text, bbox, page=1):
    return Block(id=ident, type=BlockType(kind), page=page, layout_label=kind,
                 content=BlockContent(text=text), bbox=bbox,
                 source=SourceInfo(page=page, text=text, regions=[{'page': page, 'bbox': bbox}]))


@pytest.mark.parametrize('number', ['TABLE IV', 'Table S2', '表 12'])
def test_split_table_caption_translates_as_one_box(number):
    label = block('label', 'heading', number, [.42,.11,.58,.13])
    title = block('title', 'paragraph', 'Accuracy and timing on two benchmark tasks.', [.16,.135,.84,.17])
    table = block('table', 'table', '', [.12,.18,.88,.41])
    body = block('body', 'paragraph', 'Table IV shows the effect of sample size.', [.12,.48,.48,.55])
    result = reconstruct([label, title, table, body])
    assert [b.id for b in result] == ['label','table','body']
    assert label.layout_label == 'table_caption' and label.anchor_id == table.id
    assert [r['block_id'] for r in label.source.regions] == ['label','title']
    translated = [b.model_copy(deep=True) for b in result]
    translated[0].content.text = '表 IV 两项基准任务上的准确率和耗时。'
    html = render_sections(translated, result, _safe_html)
    caption, rest = html.split('</section>', 1)
    assert 'data-role="table_caption"' in caption and '准确率和耗时' in caption
    assert 'Accuracy and timing' in caption and '准确率和耗时' not in rest
    assert 'data-role="paragraph"' in rest


def test_below_table_caption_and_unrelated_parallel_column():
    table = block('t','table','',[.10,.10,.46,.35])
    number = block('n','caption','Table 12',[.23,.36,.33,.38])
    title = block('c','paragraph','MODEL SCORES',[.17,.385,.39,.41])
    foreign = block('f','paragraph','This sentence belongs to the other column.',[.55,.38,.9,.42])
    assert [b.id for b in reconstruct([table,number,title,foreign])] == ['n','t','f']
    assert number.content.text == 'Table 12 MODEL SCORES'
    table = table.model_copy(deep=True)
    label = block('l','caption','TABLE IV',[.23,.36,.33,.38])
    body = block('b','paragraph','The next experiment was performed independently.',[.1,.39,.46,.42])
    assert [b.id for b in reconstruct([table,label,body])] == ['l','t','b']


def test_separate_glossary_under_table_preserves_translatable_legend_and_prose():
    table = block('tbl','table','',[.15,.18,.88,.35])
    table.content = BlockContent(html='<table><tr><td>Class</td></tr><tr><td>A</td></tr></table>')
    label = block('title','caption','Table IV. Classification rules.',[.15,.36,.70,.375])
    note = block('note','paragraph','𝑨 Amber, 𝑩 Blue, 𝑮 Green',[.15,.377,.48,.39])
    note.content.text = '$A$ Amber, $B$ Blue, $G$ Green'
    other = block('other','paragraph','further observations are available.',[.15,.42,.48,.49])
    blocks = reconstruct([table,label,note,other])
    assert [b.id for b in blocks] == ['title','tbl','note','other']
    assert note.type is BlockType.CAPTION and note.layout_label == 'table_note'
    assert note.anchor_id == table.id and note.placement == 'after' and len(note.source.regions)==1
    md = render_markdown(blocks)
    assert md.index('Classification rules.') < md.index('| Class |') < md.index('> $A$ Amber') < md.index('further observations')
    from app.services.ocr_edit import active_blocks, editor_payload
    edited = active_blocks(editor_payload({}, blocks), {'other':{'markdown':'Updated body.'}}, [])
    assert next(b for b in edited if b.id == 'note').layout_label == 'table_note'
    assert 'data-table-note="true"' in render_sections(edited, None, _safe_html)


@pytest.mark.parametrize('phrase', ['An unexplained statement, a second clause.',
                                    'AI improves performance, ML increases accuracy.', 'Note that rates may vary.'])
def test_ordinary_prose_directly_after_table_does_not_become_note(phrase):
    table = block('t','table','',[.1,.2,.8,.3])
    candidate = block('p','paragraph',phrase,[.1,.31,.45,.34])
    assert reconstruct([table,candidate])[-1].type is BlockType.PARAGRAPH


def test_glossary_outside_table_column_is_left_in_place():
    table = block('t','table','',[.06,.2,.47,.3])
    candidate = block('p','paragraph','A: area; V: volume',[.55,.31,.9,.34])
    assert reconstruct([table,candidate])[-1].type is BlockType.PARAGRAPH


def test_affiliations_follow_manuscript_byline_and_preserve_native_regions():
    cover = block('cover','document_title','Submission Information',[.12,.1,.88,.2])
    def b(i,t,s,box):
        return block(i,t,s,box,page=3)
    article = [b('title','document_title','Rules for Example Data',[.1,.1,.9,.17]),
        b('people','paragraph','Avery Lane and Morgan Dale',[.2,.18,.8,.22]),
        b('abs','abstract','Abstract. We assess accuracy.',[.1,.28,.46,.37]),
        b('intro','heading','I. Introduction',[.12,.43,.42,.46]),
        b('first','paragraph','This collection of',[.1,.48,.46,.69]),
        b('aff','paragraph','A. Lane and M. Dale are with the Institute of Design.',[.1,.72,.45,.75]),
        b('corr','footnote','Corresponding author: Avery Lane.',[.1,.77,.45,.79]),
        b('co','footnote','These authors contributed equally to this work.',[.1,.81,.45,.84]),
        b('rest','paragraph','measurements enables comparison.',[.53,.27,.92,.45]),
        b('fund','footnote','This work was supported by the University Research Fund.',[.1,.89,.46,.92])]
    result = reconstruct([cover,*article])
    assert [b.id for b in result] == ['cover','title','people','aff','corr','co','abs','intro','first','fund']
    assert [b.type.value for b in result[2:6]] == ['authors']*4
    assert result[-2].content.text == 'This collection of measurements enables comparison.'
    assert [r['block_id'] for r in result[-2].source.regions] == ['first','rest']
    assert result[-1].type == BlockType.FOOTNOTE


def test_gutter_repair_needs_evidence_and_respects_spanning_material():
    a = block('a','heading','A. First subsection',[.1,.48,.43,.51])
    first = block('first','paragraph','We compare several',[.1,.58,.45,.87])
    rest = block('rest','paragraph','independent models.',[.55,.12,.91,.30])
    b = block('b','heading','B. Second subsection',[.55,.36,.91,.40])
    body = block('body','paragraph','Another experiment follows.',[.55,.44,.91,.73])
    wide = block('w','heading','Main results',[.1,.91,.92,.95])
    result = reconstruct([rest,b,a,first,body,wide])
    assert [b.id for b in result] == ['a','first','b','body','w']
    assert result[1].content.text == 'We compare several independent models.'
    chart = block('chart','figure','',[.1,.48,.93,.51])
    assert [x.id for x in reconstruct([rest,chart,a])] == ['rest','chart','a']


def test_grouped_image_contains_shared_vector_legend_and_keeps_real_number(tmp_path):
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=500,height=500)
        a = block('a','figure','',[.1,.15,.4,.40])
        b = block('b','figure','',[.43,.15,.73,.40])
        for panel in (a,b):
            panel.layout_label = 'picture'
            page.draw_rect(pymupdf.Rect([n*500 for n in panel.bbox]), color=(0,0,0))
        page.draw_rect(pymupdf.Rect(385,92,411,118),color=(0,0,0),fill=(0,0,0))
        c = block('c','caption','Figure 7. (a) and (b) share a legend.',[.1,.43,.89,.49])
        grouped = reconstruct(group_figure_panels(page,[a,b,c],tmp_path,_crop))
        assert len(grouped) == 2 and grouped[0].bbox[2] >= .82
        assert [r['block_id'] for r in grouped[0].source.regions] == ['a','b']
        assert (tmp_path/grouped[0].content.image_path).is_file()
        assert grouped[1].anchor_id == grouped[0].id
        assert render_markdown(grouped).count('![图 7]') == 1
        separate = block('other','caption','Fig. 8. A different result.',[.46,.43,.88,.48])
        assert len(group_figure_panels(page,[a,b,c,separate],tmp_path,_crop)) == 4


def test_three_columns_with_numbered_subsections_keep_column_order():
    sections = []
    for i,x in enumerate((.07,.37,.67), 1):
        sections.append([block(f'h{i}','heading',f'3.{i} Example section',[x,.20,x+.24,.23]),
                         block(f'b{i}','paragraph','A complete paragraph.',[x,.28,x+.24,.69])])
    interleaved = [column[row] for row in (0,1) for column in sections]
    assert [b.id for b in reconstruct(interleaved)] == ['h1','b1','h2','b2','h3','b3']


def test_nested_scripts_come_from_glyph_geometry_without_changing_source():
    def span(text,font,size,x,y,width,flags=0):
        return dict(text=text,font=font,size=size,flags=flags,origin=(x,y),bbox=(x,y-size,x+width,y+1))
    spans = [span('Vector ', 'Times',10,0,50,35), span('Q','CMBX10',10,36,50,7,16),
             span('∈','Symbol',10,44,50,6),span('R','MSBM10',10,51,50,7),
             span('K','CMMI7',7,58,46.5,4),span('min','Times',5,62,47.5,8),
             span(' is measured.', 'Times',10,74,50,60)]
    raw = ''.join(s['text'] for s in spans)
    runs = _runs({'spans':spans})
    with pymupdf.open() as doc:
        page = doc.new_page()
        marked, evidence = mark_formulas(raw,page.rect,[(page.rect,''.join(raw.split()),runs)],page,'b')
    assert marked == r'Vector $\mathbf{Q}\in \mathbb{R}^{K_{\mathrm{min}}}$ is measured.'
    assert evidence[0]['text'] == 'Q∈RKmin' and evidence[0]['page'] == 1
    assert _runs({'spans':[span('normal words in prose','Times',10,1,50,100)]}) == []
    assert _runs({'spans':[span('The value of α is reported.', 'Times',10,1,50,100)]}) == []
