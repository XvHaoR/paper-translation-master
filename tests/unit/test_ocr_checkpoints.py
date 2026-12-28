"""Integration through real, temporary PDFs and a deterministic PaddleOCR stand-in."""
import json
from pathlib import Path

import pymupdf
import pytest

from app.parsing.paddleocr_vl import PaddleOcrVlParser
from app.pipeline.orchestrator import Orchestrator, ConvertOptions


class Page:
    def __init__(self, index, count, text):
        self.raw = {"page_index":index, "page_count":count, "width":1000, "height":1000,
                    "parsing_res_list":[{"block_label":"text", "block_content": text, "block_bbox":[100,100,900,150]}]}

    def save_to_json(self, save_path):
        (Path(save_path)/"page.json").write_text(json.dumps(self.raw), "utf-8")

    def save_to_markdown(self, save_path):
        root = Path(save_path)
        (root/"page.md").write_text(self.raw["parsing_res_list"][0]["block_content"], "utf-8")
        (root/"imgs").mkdir()
        (root/"imgs"/"evidence.png").write_bytes(b"evidence")


class Model:
    def __init__(self, interrupt_at=None):
        self.interrupt_at = interrupt_at
        self.requests = []

    def predict_iter(self, path, **_):
        with pymupdf.open(path) as pdf:
            pages = [page.get_text().strip() for page in pdf]
        self.requests.append(pages)
        for index, text in enumerate(pages):
            if index == self.interrupt_at:
                raise RuntimeError("stopped")
            yield Page(index, len(pages), text)


def parser(model):
    engine = PaddleOcrVlParser(vl_backend="", pipeline_version="1.8")
    engine._ocr = model
    return engine


@pytest.fixture
def paper(tmp_path):
    pdf = tmp_path/"small.pdf"
    with pymupdf.open() as doc:
        for text in ("First", "Second", "Third"):
            doc.new_page().insert_text((50,100), text)
        doc.save(pdf)
    return pdf


def test_restart_uses_complete_prefix_and_publishes_only_once(tmp_path, paper):
    output = tmp_path/"assets"/"official"
    with pytest.raises(RuntimeError, match="前 2 页"):
        parser(Model(2)).recognize_document(paper, output, checkpoints=True)
    assert not output.exists()
    resume = []
    model = Model()
    pages = parser(model).recognize_document(paper, output, checkpoints=True, resumed=resume.append)
    assert resume == [2] and model.requests == [["Third"]]
    assert [p.markdown for p in pages] == ["First","Second","Third"]
    assert [p.raw["page_index"] for p in pages] == [0,1,2]
    assert {p.raw["page_count"] for p in pages} == {3}
    assert all((p.output_dir/"imgs"/"evidence.png").is_file() for p in pages)
    assert not (tmp_path/"assets"/".ocr-pending").exists()
    with pytest.raises(RuntimeError, match="前 1 页"):
        parser(Model(1)).recognize_document(paper, output, checkpoints=True, force=True)
    assert (output/"page-003"/"page.md").read_text() == "Third"
    model = Model()
    parser(model).recognize_document(paper, output, checkpoints=True)
    assert model.requests == [["Second","Third"]]


@pytest.mark.parametrize("change", ["model","force","pdf","corrupt","missing","renamed"])
def test_cannot_resume_wrong_or_incomplete_pages(tmp_path, paper, change):
    output = tmp_path/"assets"/"official"
    with pytest.raises(RuntimeError):
        parser(Model(2)).recognize_document(paper, output, checkpoints=True)
    model = Model()
    engine = parser(model)
    saved = tmp_path/"assets"/".ocr-pending"/"page-002"
    if change == "model":
        engine.precision = "fp16"
    elif change == "pdf":
        with pymupdf.open(paper) as doc:
            doc.set_metadata({"title":"New source"})
            paper = tmp_path/"different.pdf"
            doc.save(paper)
    elif change == "corrupt":
        (saved/"page.json").write_bytes(b"{}")
    elif change == "missing":
        (saved/"imgs"/"evidence.png").unlink()
    elif change == "renamed":
        paper = paper.rename(tmp_path/"different-name.pdf")
    pages = engine.recognize_document(paper, output, checkpoints=True, force=(change=="force"))
    assert [p.markdown for p in pages] == ["First","Second","Third"]
    offset = 1 if change in ("corrupt","missing") else 2 if change == "renamed" else 0
    assert model.requests == [["First","Second","Third"][offset:]]


class MissedPageModel(Model):
    def __init__(self, recover):
        super().__init__()
        self.recover = recover

    def predict_iter(self, path, **_):
        with pymupdf.open(path) as pdf:
            retry = len(pdf) == 1 and pdf[0].get_images()
            self.requests.append(len(pdf))
            if retry:
                yield Page(0, 1, "rescued text" if self.recover else " ")
                return
            for i, page in enumerate(pdf):
                yield Page(i, len(pdf), " " if i == 1 else page.get_text().strip())


@pytest.mark.parametrize("recover", [True, False])
def test_flatten_only_the_missing_inked_page_or_show_review_image(tmp_path, paper, recover):
    from app.services.translation_export import create_ocr_export
    model = MissedPageModel(recover)
    result = Orchestrator(tmp_path/"workspace", recognizer=parser(model)).convert(
        paper, ConvertOptions(ocr_mode="official"))
    assert result.ok and model.requests == [3, 1]
    if recover:
        raw = json.loads((result.doc_dir/"assets/official/page-002/page.json").read_text("utf8"))
        assert raw["page_index"] == 1 and raw["page_count"] == 3 and raw["paperloom_flattened"]
        assert [b.content.text for b in result.ir.blocks] == ["First","rescued text","Third"]
    else:
        missing, = [b for b in result.ir.blocks if b.id == "p002-review"]
        assert missing.quality.needs_review and (result.doc_dir/missing.content.image_path).is_file()
        meta = create_ocr_export(result.doc_dir)
        output = result.doc_dir/"ocr"/meta["id"]
        html = (output/"index.html").read_text("utf8")
        assert "本页未识别到正文" in html and "p002-review" in html


def test_actual_blank_page_gets_no_retry_or_warning(tmp_path):
    with pymupdf.open() as doc:
        doc.new_page().insert_text((50,60), "Intro")
        doc.new_page()
        doc.save(tmp_path/"book.pdf")
    model = MissedPageModel(False)
    result = Orchestrator(tmp_path/"workspace", recognizer=parser(model)).convert(
        tmp_path/"book.pdf", ConvertOptions(ocr_mode="official"))
    assert result.ok and model.requests == [2]
    assert all(b.id != "p002-review" for b in result.ir.blocks)


def test_orchestrator_retries_and_never_reuses_partial_range_as_complete(tmp_path, paper):
    running = Model(1)
    convert = Orchestrator(tmp_path/"workspace", recognizer=parser(running)).convert
    opts = ConvertOptions(ocr_mode="official", pages="1")
    assert not convert(paper, opts).ok
    running.interrupt_at = None
    partial = convert(paper, opts)
    assert partial.ok and running.requests[-1] == ["Second","Third"]
    assert [p.number for p in partial.ir.pages] == [1]
    full = convert(paper, ConvertOptions(ocr_mode="official"))
    assert full.ok and [p.number for p in full.ir.pages] == [1,2,3]
    assert len(running.requests) == 2  # all pages were verified, only the saved IR was partial
    assert convert(paper, ConvertOptions(ocr_mode="official")).ok
    assert len(running.requests) == 2
    assert convert(paper, ConvertOptions(ocr_mode="official", force=True)).ok
    assert len(running.requests) == 3


def test_cached_pages_are_not_trusted_if_image_is_missing_or_cache_contains_personal_files(tmp_path, paper):
    output = tmp_path/"assets"/"official"
    fake = Model()
    engine = parser(fake)
    original = engine.recognize_document(paper, output, checkpoints=True)
    assert engine.recognize_document(paper, output, checkpoints=True)[1].raw == original[1].raw
    assert len(fake.requests) == 1
    (output/"page-003"/"imgs"/"evidence.png").unlink()
    engine.recognize_document(paper, output, checkpoints=True)
    assert len(fake.requests) == 2
    note = output/"notes.txt"
    note.write_text("Keep this",encoding="utf-8")
    with pytest.raises(RuntimeError, match="保留原目录"):
        engine.recognize_document(paper, output, checkpoints=True, force=True)
    assert note.read_text(encoding="utf-8") == "Keep this"
