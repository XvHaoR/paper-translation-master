"""Independent column ownership, cells and source evidence for dense layouts."""
import xml.etree.ElementTree as ET

from bs4 import BeautifulSoup
import pymupdf
import pytest

from app.models.ir import Block, BlockContent, BlockType as T
from app.parsing.algorithm_tables import recover_algorithm_tables
from app.parsing.parallel_tables import _split_html, _tokens
from app.services.figure_export import export_figures
from app.services.offline_reader import render_sections
from app.services.paper_semantics import prepare_blocks
from app.services.translator import translatable
from app.services.translation_export import _safe_html

PAGES = {"pages":[{"number":1,"width":500,"height":500}]}
PARALLEL = (
    '<table><tr><th>Algorithm 1 Fit</th><th>Algorithm 2 Test</th></tr>'
    '<tr><td>1: repeat</td><td>1: for i do</td></tr>'
    '<tr><td>2: adjust</td><td>2: if $x &lt; 2$ then return</td></tr>'
    '<tr><td>$y_i = x_i$</td><td>3: end for</td></tr>'
    '<tr><td>3: until done</td><td></td></tr></table>'
)
TABLE = (
    '<table><tr><th>Run</th><th>Mean</th><th>Class</th><th>Deviation</th></tr>'
    '<tr><td rowspan="2">base</td><td>10</td><td>blue</td><td>13</td></tr>'
    '<tr><td>20</td><td>green</td><td>6</td></tr></table>'
)


def table(text):
    return Block(id="sample", type=T.TABLE, page=1, order=0,
                 bbox=[.06,.1,.94,.32], content=BlockContent(html=text))


def rules(page):
    for x in (30,260):
        for y in (50,75,160):
            page.draw_line((x,y),(x+210,y),width=.5)


def test_two_verified_numbered_algorithms_get_independent_locations(tmp_path):
    with pymupdf.open() as pdf:
        page=pdf.new_page(width=500,height=500)
        rules(page)
        for x, title, start, stop in ((30,"Algorithm 1 Fit","repeat","until done"),
                                      (260,"Algorithm 2 Test","for i do","end for")):
            for y,text in ((63,title),(90,"1: "+start),(106,"2:    adjust"),(135,"3: "+stop)):
                page.insert_text((x+2,y),text,fontsize=10)
        pdf.save(tmp_path/"original.pdf")
    original=table(PARALLEL)
    blocks=prepare_blocks([original],PAGES,tmp_path)
    assert original.type is T.TABLE and original.content.html==PARALLEL
    assert [b.id for b in blocks]==["sample","sample-algo-2"]
    left,right=blocks
    assert left.bbox[2]<right.bbox[0] and left.bbox[3]==right.bbox[3]
    assert "$y_i = x_i$" in left.content.text and "x < 2" in right.content.text
    assert "Algorithm 2" not in left.content.text
    assert all(b.type is T.ALGORITHM and not b.content.html and not b.quality.needs_review for b in blocks)
    assert all(not translatable(b.model_dump(mode="json")) for b in blocks)
    exported=export_figures(blocks,PAGES,tmp_path,tmp_path/"out")
    assert len({b.content.image_path for b in exported})==2
    assert all((tmp_path/"out"/b.content.image_path).is_file() for b in exported)


def test_ambiguous_scan_keeps_whole_crop_instead_of_guessing_positions():
    original=table(PARALLEL)
    item,=recover_algorithm_tables([original],None)
    assert item.type is T.ALGORITHM and item.quality.needs_review
    assert item.bbox==original.bbox and item.content.text.count("Algorithm")==2
    assert item.content.text.index("until done")<item.content.text.index("Algorithm 2")
    assert item.content.text.count("2: ")==2


@pytest.mark.parametrize("other", [
    PARALLEL.replace("2: adjust","3: adjust"),
    PARALLEL.replace("3: end for","3: measured"),
    PARALLEL.replace("Algorithm 2","Algorithm 1"),
    PARALLEL.replace("<td>",'<td colspan="2">',1),
    PARALLEL.replace("<td>1: repeat","<td>1. Results"),
    PARALLEL.replace("Algorithm 2 Test","Training duration"),
    TABLE,
])
def test_data_columns_and_ambiguous_tables_are_not_executable_text(other):
    original=table(other)
    assert recover_algorithm_tables([original],None)==[original]
    assert original.type is T.TABLE


def caption(n, x):
    return Block(id="cap"+str(n),type=T.CAPTION,page=1,order=n,
                 bbox=[x,.33,x+.2,.36],content=BlockContent(text=f"Table {n}: Results"))


def data_page(tmp_path):
    with pymupdf.open() as pdf:
        page=pdf.new_page(width=500,height=500)
        rules(page)
        for x,lines in ((40,("Run Mean","base 10","20")),(280,("Class Deviation","blue 13","green 6"))):
            for y,line in zip((68,98,130),lines):
                page.insert_text((x,y),line,fontsize=11)
        pdf.save(tmp_path/"original.pdf")


def test_independent_grid_and_caption_assignment_preserves_spans_and_numbers(tmp_path):
    data_page(tmp_path)
    original=[table(TABLE),caption(1,.15),caption(2,.61)]
    blocks=prepare_blocks(original,PAGES,tmp_path)
    a,b,c,d=blocks
    assert a.type is b.type is T.TABLE and a.id!=b.id
    assert c.anchor_id==a.id and d.anchor_id==b.id
    assert a.bbox[2]<b.bbox[0] and a.content.cols==b.content.cols==2
    assert "rowspan" in a.content.html and "rowspan" not in b.content.html
    assert "20" in a.content.html and "green" in b.content.html and "base" not in b.content.html
    expected=[td.text for td in ET.fromstring(TABLE).iter("td")]
    assert sorted(td.text for block in (a,b) for td in ET.fromstring(block.content.html).iter("td")) == sorted(expected)
    assert original[0].content.html==TABLE
    assert [b.id for b in prepare_blocks(blocks,PAGES,tmp_path)]==[b.id for b in blocks]
    saved=export_figures(blocks,PAGES,tmp_path,tmp_path/"out")
    translated=[b.model_copy(deep=True) for b in saved]
    translated[0].content.html=translated[0].content.html.replace("base","基线")
    html=BeautifulSoup(render_sections(translated,saved,_safe_html),"html.parser")
    left=html.select_one('[data-block-id="sample"]')
    assert len(left.select("table"))==2 and len(left.select(".pl-program-original img"))==1
    assert not left.select("table img") and not left.select(".paper-warning")
    assert "基线" in left.select_one(".pl-target").get_text()


def test_conflicting_values_warn_without_inventing_rows_or_modifying_user_layout(tmp_path):
    data_page(tmp_path)
    b=table(TABLE.replace("20","21"))
    blocks=[b,caption(1,.15),caption(2,.61)]
    first,_,_=prepare_blocks(blocks,PAGES,tmp_path)
    assert first.quality.needs_review and "21" in first.content.html
    b.placement="manual"
    first,_,_=prepare_blocks(blocks,PAGES,tmp_path)
    assert first.placement=="manual" and not first.quality.needs_review
    assert first.content.html==b.content.html


def test_never_slice_a_cell_that_spans_both_grids():
    evidence=[_tokens("Scores Run base 10 20"),_tokens("Class Deviation blue 13 green 6")]
    merged=TABLE.replace("<th>Run</th><th>Mean</th><th>Class</th>",'<th>Run</th><th colspan="2">Scores Class</th>')
    assert _split_html(merged,evidence) is None
    assert _split_html(TABLE.replace('rowspan="2"','rowspan="99"'),evidence) is None


def test_direct_download_keeps_programs_and_real_math_separate(tmp_path):
    from app.pipeline.orchestrator import Orchestrator, ConvertOptions
    from app.parsing.paddleocr_vl import OfficialPageResult

    pdf_path=tmp_path/"sample.pdf"
    with pymupdf.open() as pdf:
        pdf.new_page(width=500,height=500).insert_text((30,90),"Program")
        pdf.save(pdf_path)

    class Model:
        def recognize_document(self,pdf,output):
            items=[{"block_label":"table","block_content":PARALLEL,"block_bbox":[30,50,470,160]},
                   {"block_label":"text","block_content":"PBMATHPLACEHOLDER0X and $g_i$.",
                    "block_bbox":[20,170,400,205]}]
            return [OfficialPageResult(1,{"width":500,"height":500,"parsing_res_list":items},
                                       "(algorithm omitted by vendor)",output)]

    job=Orchestrator(tmp_path/"work",recognizer=Model()).convert(
        pdf_path,ConvertOptions(ocr_mode="official",force=True))
    assert job.ok,job.errors
    md=(job.doc_dir/"export.md").read_text("utf8")
    assert "Algorithm 1" in md and "Algorithm 2" in md and "\x60\x60\x60pseudocode" in md
    soup=BeautifulSoup((job.doc_dir/"index.html").read_text("utf8"),"html.parser")
    program=soup.select_one(".official-page-content pre code")
    assert "$y_i = x_i$" in program.get_text() and "$x < 2$" in program.get_text()
    assert not program.select("[data-latex]")
    assert [node["data-latex"] for node in soup.select(".official-page-content [data-latex]")]==["g_i"]
    assert "PBMATHPLACEHOLDER0X" in soup.select_one(".official-page-content").get_text()
    raw=(job.doc_dir/"raw/parser-output.json").read_text("utf8")
    assert "<table>" in raw
