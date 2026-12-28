from app.models.ir import Block, BlockContent, BlockType, SourceInfo
from app.parsing.reading_flow import reconstruct
from app.rendering.markdown_exporter import render_markdown
from app.rendering.markdown_util import list_item_bodies
from app.services.translation_export import reader_page


def block(key, kind, text, y):
    box = [.10,y,.70,y+.014]
    return Block(id=key, page=1, type=BlockType(kind), bbox=box,
                 content=BlockContent(text=text), source=SourceInfo(text=text, page=1))


def test_publisher_front_matter_moves_as_a_group_and_prints_license_once():
    lead = 'Available online 10 April 2030 © 2030 The Authors. Published under'
    data = [
        ('journal','heading','Journal of Example Results',.11),
        ('title','heading','Measurements of patterned materials',.19),
        ('authors','paragraph','Anne Green a,b,∗, J. Blue b',.23),
        ('aff','paragraph','a College of Engineering, Example University',.26),
        ('abs','heading','A R T I C L E  I N F O   A B S T R A C T',.31),
        ('intro','paragraph','One study received a revised score.',.54),
        ('contact','paragraph','∗ Corresponding authors.',.81),
        ('emails','paragraph','E-mail addresses: a@example.org (A. Green), b@example.org (J. Blue).',.834),
        ('dates','paragraph','https://doi.org/10.0000/example Received 1 March 2030. '+lead,.863),
        ('license','paragraph',lead+' the CC BY license.',.881),
    ]
    blocks = reconstruct([block(*values) for values in data])
    assert [b.id for b in blocks] == ['journal','title','authors','aff','contact','emails','dates','abs','intro']
    assert blocks[1].type == BlockType.DOCUMENT_TITLE
    assert all(b.type == BlockType.AUTHORS for b in blocks[2:7])
    assert [r['block_id'] for r in blocks[6].source.regions] == ['dates','license']
    assert render_markdown(blocks).count('Available online') == 1
    assert blocks[-1].type == BlockType.PARAGRAPH


def test_list_renders_one_marker_in_original_and_translation():
    original = block('list','list','• Features: projected inputs',.4)
    translated = original.model_copy(deep=True)
    translated.content.items = ['- • 特征：投影输入', '•融合层']
    assert render_markdown([original]).strip() == '- Features: projected inputs'
    assert render_markdown([translated]).strip() == '- 特征：投影输入\n- 融合层'
    page = reader_page('Example','zh','列表','List',blocks=[translated],originals=[original])
    assert '<li>Features: projected inputs</li>' in page and '<li>特征：投影输入</li>' in page
    assert list_item_bodies(None, '-3 is a value\n• A • B\n**bold**') == ['-3 is a value','A • B','**bold**']


def test_reference_doi_needs_evidence_of_publication_history():
    data = [('title','document_title','Sample article title',.10),
            ('name','authors','Anne Green',.20),('abs','abstract','Abstract.',.30),
            ('doi','footnote','https://doi.org/10.1234/reference',.72),
            ('cite','footnote','https://doi.org/10.1234/cited See the cited work for measurements.',.78),
            ('article','paragraph','DOI: 10.0000/example',.85),
            ('date','paragraph','Published online: April 10, 2030.',.872)]
    result = {b.id:b for b in reconstruct([block(*values) for values in data])}
    assert result['doi'].type == result['cite'].type == BlockType.FOOTNOTE
    assert result['article'].type == result['date'].type == BlockType.AUTHORS
