import json
from bs4 import BeautifulSoup

from app.models.ir import Block, BlockContent, BlockType
from app.services import paper_terms, translator
from app.services.translation_export import reader_page


def test_definitions_are_literal_unambiguous_and_section_scoped():
    terms = paper_terms.collect([
        ("intro","paragraph","Here we use a convolutional neural network (CNN), and signal-to-noise ratio (SNR)."),
        ("formula","equation_block","leaf area index (LAI)"),
        ("code","algorithm","Principal Component Analysis (PCA)"),
        ("next","abstract","Carbon–nitrogen–phosphorus (CNP) and leaf area index (LAI) were measured."),
        ("caption","caption","A different local area index (LAI)."),
        ("body","paragraph","Random words (Fig.). A formula (DOI). A trailing reference (REFERENCES)."),
    ])
    assert {k:v.phrase for k,v in terms.items()} == {
        "CNN":"convolutional neural network","SNR":"signal-to-noise ratio","CNP":"Carbon–nitrogen–phosphorus"}
    assert terms["CNP"].block_id == "next"
    text = paper_terms.context(terms, ["Our CNNs do not rely on CNP2 or snr."])
    assert "convolutional neural network" in text and "CNP" not in text and "SNR" not in text
    assert not paper_terms.context(terms, ["A convolutional neural network (CNN)."])


def test_reader_anchors_terms_on_original_not_translation():
    originals = [Block(id="first",page=1,type=BlockType.PARAGRAPH,content=BlockContent(
        text="We tested the support vector machine (SVM)."))]
    translated = [originals[0].model_copy(deep=True)]
    translated[0].content.text = "我们测试了支持向量机（SVM）。"
    soup = BeautifulSoup(reader_page("Demo","zh","",blocks=translated,originals=originals),"html.parser")
    sections = soup.select("[data-paper-terms]")
    assert len(sections) == 1 and sections[0]["data-block-id"] == "first"
    assert json.loads(sections[0]["data-paper-terms"]) == [["SVM","support vector machine"]]


def test_context_contains_only_matched_definition_across_sections(tmp_path):
    blocks = [
        ("a","abstract","Our support vector machine (SVM) outperforms a random forest (RF). [ID:3]"),
        ("b","heading","Independent tests"),
        ("c","paragraph","[ID:7] is a literal marker."),
        ("d","paragraph","The SVM is accurate."),
    ]
    data = {"blocks":[{"id":i, "type":t, "content":{"text":s}} for i,t,s in blocks]}
    (tmp_path/"document.json").write_text(json.dumps(data),"utf-8")
    sent=[]
    def send(*a,**kw):
        sent.append(a[3][-1]["content"])
        return "[ID:0] 支持向量机很准确。"
    translator.translate_batch(tmp_path,["d"],{},translator.TranslateCache(tmp_path/"cache"),send,exact=True)
    assert "SVM = support vector machine" in sent[0] and "RF =" not in sent[0]
    assert "[ID:3]" not in sent[0] and "[ID:7]" not in sent[0]
