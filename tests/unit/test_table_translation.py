import json
from pathlib import Path
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.models.ir import Block, BlockContent, BlockType, DocumentIR, DocumentMeta
from app.server import create_app
from app.services import translator
from app.services.ocr_edit import import_source, prepare_or_save
from app.services.table_translation import TablePlan, MAX_LABELS_PER_REQUEST
from app.services.translation_export import create_ocr_export, create_translation, IncompleteTranslation
from app.services.translation_layout import synchronize, LegacyTargets

CONFIG = {"llm_base_url": "http://unused.invalid/v1", "llm_model": "test", "lang_to": "zh"}
TABLE = r"""<table><thead>
<tr><th rowspan="2">Treatment</th><th colspan="2"><strong>Leaf area</strong> (cm<sup>2</sup>)</th></tr>
<tr><th>Mean ± SE</th><th>Change (%)</th></tr></thead><tbody>
<tr><td>Control<sup>a</sup></td><td>−1.24 ± 0.30</td><td>12.5%</td></tr>
<tr><td>Control<sup>b</sup></td><td>1.03e−4</td><td>$\beta_i$</td></tr>
<tr><td>Group A</td><td>CO<sub>2</sub></td><td>P &lt; 0.05</td></tr></tbody></table>"""
LABELS = {"Treatment": "处理", "Leaf area": "叶面积", "Mean": "均值", "Change": "变化",
          "Control": "对照", "Group": "组别", "Height": "高度", "Sample": "样本"}


def document(root, table=None, *, prose=True):
    directory = root / "documents" / "fixture"
    directory.mkdir(parents=True)
    blocks = [Block(id="tbl", type=BlockType.TABLE, page=2, order=1, bbox=[.1, .2, .6, .8],
                    content=table or BlockContent(html=TABLE))]
    if prose:
        blocks.insert(0, Block(id="intro", type=BlockType.PARAGRAPH, content=BlockContent(text="Example sentence.")))
    ir = DocumentIR(document=DocumentMeta(id="fixture", title="Fixture"), blocks=blocks)
    (directory / "document.json").write_text(ir.model_dump_json(), encoding="utf-8")
    return directory


def fake_translator(monkeypatch, *, drop="", fail=False):
    original = translator.translate_batch
    calls = []

    def post(_url, _key, _model, messages, **kwargs):
        content = messages[-1]["content"]
        if len(messages) > 1 and "excerpt" in messages[0]["content"]:
            calls.append([content])
            if fail:
                raise ValueError("provider failure")
            return LABELS[content]
        inputs = translator.parse_batch_output(content.split("\n请把每条")[0], 1000)
        calls.append(list(inputs.values()))
        return "\n".join(f"[ID:{i}] {LABELS.get(label, '译文' + label)}"
                         for i, label in inputs.items() if label != drop)

    monkeypatch.setattr(translator, "translate_batch", lambda *a, **kw: original(*a, **({"http_post": post} | kw)))
    return calls


def test_bilingual_structured_table_and_cached_retry(tmp_path, monkeypatch):
    directory = document(tmp_path)
    before = (directory / "document.json").read_bytes()
    calls = fake_translator(monkeypatch, drop="Mean")
    cache = translator.TranslateCache(tmp_path / "cache.json")
    export = create_translation(directory, CONFIG, cache)
    assert export["translated_blocks"] == 2 and export["table_translation"]
    assert ["Mean"] in calls
    assert ["Treatment", "Leaf area", "Mean", "Change", "Control", "Group"] in calls
    saved = directory / "translations" / export["id"]
    page = (saved / "index.html").read_text("utf-8")
    parser = LegacyTargets()
    parser.feed(page)
    target = parser.targets["tbl"]
    assert 'rowspan="2"' in target and 'colspan="2"' in target
    assert '<strong>叶面积</strong> (cm<sup>2</sup>)' in target
    assert '对照<sup>a</sup>' in target and '对照<sup>b</sup>' in target
    assert '组别 A' in target and '均值 ± SE' in target and '变化 (%)' in target
    assert '1.03e−4' in target and '−1.24 ± 0.30' in target and '12.5%' in target
    assert 'CO<sub>2</sub>' in target and 'P &lt; 0.05' in target and r'data-latex="\beta_i"' in target
    assert page.count("<table>") == 2 and 'data-block-id="tbl" data-page="2"' in page
    assert 'Treatment' in (saved / "original.md").read_text("utf-8")
    assert '处理' in (saved / "translation.md").read_text("utf-8")
    assert (directory / "document.json").read_bytes() == before
    calls.clear()
    result = translator.translate_batch(directory, ["tbl"], CONFIG, cache)
    assert result["total_units"] == 1 and result["results"]["tbl"]["cached"] and not calls


def test_untouched_data_image_and_untrusted_markup():
    data = "1.23 ± 0.3 kg m⁻² yr⁻¹|0012|R²|pH|CO₂|≤0.05|−3.4e+05|µmol m⁻² s⁻¹|$x^2$|GPP|A|B"
    value = "<table><tr>" + "".join(f"<td>{v}</td>" for v in data.split("|")) + "</tr></table>"
    assert not TablePlan({"html": value}).labels
    assert not TablePlan({"image_path": "table.png"}).labels
    plan = TablePlan({"html": '<table onclick="test()"><tr><td>Height (m²)</td></tr></table>'})
    assert list(plan.labels) == ["Height"]
    assert 'onclick' not in plan.render({"Height": "高度"})
    for bad in ("", "高度 99", "<script>evil()</script>", "$x$", "abc|def"):
        with pytest.raises(ValueError):
            plan.render({"Height": bad})


def test_method_ids_and_units_cannot_be_partially_translated():
    from app.rendering.markdown_util import clean_table_html
    table = ("<table><tr><th>Time per Tree (sec)</th><th>Test AUC</th><th>NDCG@10</th></tr>"
             "<tr><td>TreeNet (colsample=0.5)</td><td>R.gbm</td><td>pGBRT</td></tr></table>")
    plan = TablePlan({"html":table})
    assert list(plan.labels) == ["Time per Tree", "Test"]
    assert plan.render({"Time per Tree":"每棵树耗时","Test":"测试"}) == (
        clean_table_html(table).replace("Time per Tree","每棵树耗时").replace("Test","测试"))
    with pytest.raises(ValueError):
        plan.render({"Time per Tree":"每棵树耗时","Test":"测试 ≤"})


def test_markdown_only_and_no_partial_publication(tmp_path, monkeypatch):
    directory = document(tmp_path, BlockContent(text="|Sample|Height (cm)|\n|---|---|\n|Control|12.00|"), prose=False)
    cache = translator.TranslateCache(tmp_path / "cache")
    with monkeypatch.context() as patch:
        fake_translator(patch, drop="Control", fail=True)
        with pytest.raises(IncompleteTranslation, match="表格内"):
            create_translation(directory, CONFIG, cache)
    assert not list(directory.glob("translations/*/manifest.json"))
    calls = fake_translator(monkeypatch)
    artifact = create_translation(directory, CONFIG, cache)
    assert calls == [["Control"]]
    md = (directory / "translations" / artifact["id"] / "translation.md").read_text("utf-8")
    assert "| 样本 | 高度 (cm) |" in md and "| 对照 | 12.00 |" in md


def test_table_requests_are_bounded_and_deduplicated(tmp_path, monkeypatch):
    labels = ["Sample " + chr(0x4e00 + i) for i in range(60)]
    table = "<table>" + "".join(f"<tr><td>{x}</td><td>{x}</td></tr>" for x in labels) + "</table>"
    directory = document(tmp_path, BlockContent(html=table), prose=False)
    calls = fake_translator(monkeypatch)
    result = translator.translate_batch(directory, ["tbl"], CONFIG, translator.TranslateCache(tmp_path / "cache"))
    assert sorted(v for group in calls for v in group) == labels
    assert max(map(len, calls)) <= MAX_LABELS_PER_REQUEST
    assert result["results"]["tbl"]["text"].count("译文") == 120


def test_old_snapshot_tables_only_and_edited_table(tmp_path, monkeypatch):
    directory = document(tmp_path)
    ocr = create_ocr_export(directory)
    source = directory / "ocr" / ocr["id"]
    revision = ocr["source_revision"]
    edited = tmp_path / "edited-sources" / "fixture" / revision
    import_source(source / "source.zip", edited, revision)
    calls = fake_translator(monkeypatch)
    cache = translator.TranslateCache(tmp_path / "cache.json")
    # Recreate a 0.8.6 source/translation pair with untranslated tables.
    with monkeypatch.context() as patch:
        old = translator.translatable
        patch.setattr(translator, "translatable", lambda b, **kw: old(b, include_tables=False))
        exported = create_translation(directory, CONFIG, cache, source_dir=edited)
    saved = directory / "translations" / exported["id"]
    manifest = json.loads((saved / "manifest.json").read_text("utf-8"))
    assert "table_translation" not in manifest
    old_html = (saved / "index.html").read_bytes()
    calls.clear()
    (tmp_path / "settings.json").write_text(json.dumps(CONFIG))
    with TestClient(create_app(Settings(workspace=tmp_path))) as client:
        response = client.post("/api/documents/fixture/translated-edits", json={
            "tables_only": True, "blocks": ["intro"], "lang_to": "zh", "revision": revision})
        assert response.status_code == 200, response.text
        texts = response.json()["texts"]
    assert set(texts) == {"tbl"} and "Example sentence." not in str(calls)
    output = tmp_path / "upgraded"
    request = tmp_path / "request.json"
    request.write_text(json.dumps(dict(operation="retranslate", tables_only=True, ocr=str(source),
        translation=str(saved), texts=texts, revision=revision, output=str(output), result=str(tmp_path / "result.json"))))
    subprocess.run([sys.executable, str(Path(__file__).resolve().parents[2] / "scripts/edit_saved_ocr.py"),
                    str(request)], check=True)
    assert (saved / "index.html").read_bytes() == old_html
    md = (output / "translation.md").read_text("utf-8")
    assert "译文Example sentence." in md and "处理" in md
    next_ocr = tmp_path / "ocr2"
    prepare_or_save(source, next_ocr, tmp_path, dict(save=True, base_revision=ocr["edit_revision"],
        changes={"intro":{"role":"abstract"}}))
    sync = synchronize(output, source, next_ocr, tmp_path / "synced")
    assert not sync["pending"] and "处理" in (tmp_path / "synced/translation.md").read_text("utf-8")
    changed = tmp_path / "changed"
    prepare_or_save(source, changed, tmp_path, dict(save=True, base_revision=ocr["edit_revision"],
        changes={"tbl":{"markdown":"|Height|Sample|\n|---|---|\n|1.2|A|"}}))
    pending = synchronize(output, source, changed, tmp_path / "pending")
    assert pending["pending"] == ["tbl"]
    done = synchronize(tmp_path / "pending", changed, changed, tmp_path / "done", {"tbl": LABELS})
    assert not done["pending"] and "| 高度 | 样本 |" in (tmp_path / "done/translation.md").read_text("utf-8")
