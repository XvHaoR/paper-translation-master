"""Isolated mainline feature and native-context regressions. No network calls."""
import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))
from app.services import translator as tr
from app.services.llm_transport import TransportError
from app.services.translation_batches import normalize_markers
from app.services.contextual_translation import _neighbor


def record(name, text, kind="paragraph", page=1):
    return {"id": name, "type": kind, "page": page, "content": {"text": text}}


def translate(root, blocks, model, *, selected=None, enhanced=False, **kwargs):
    path = root / "document.json"
    path.write_text(json.dumps({"blocks": blocks, "document": {"id": "sample", "title": "Methods"}}),
                    encoding="utf8")
    options = {**tr.DEFAULT_SETTINGS, "llm_context_enabled": enhanced, "llm_concurrency": 1, **kwargs}
    return tr.translate_batch(root, selected or [b["id"] for b in blocks], options,
                              tr.TranslateCache(root / "cache.json"), model)


def test_marker_variants_leave_body_intact():
    data = "【ＩＤ：０】 【【Ｂ０】】ＬＬＭ，见［12］及［［ＥＱ ０］］。"
    assert normalize_markers(data) == "[ID:0] [[B0]]ＬＬＭ，见［12］及[[EQ0]]。"
    assert tr.parse_batch_output("[ID:0]A[ID:1]B[ID:0]C", 2) == {0: "", 1: "B"}


def test_full_width_roundtrip_without_extra_calls(tmp_path):
    calls = []
    def model(*args, **kwargs):
        calls.append(args)
        return "［ID：０］ 【【B０】】代入［［ＥＱ０］］。［［Ｂ１］］继续。"
    blocks = [record("a", "Use $x_i$."), record("b", "Continue.")]
    r = translate(tmp_path, blocks, model)["results"]
    assert r["a"]["text"] == "代入$x_i$。" and r["b"]["text"] == "继续。"
    assert len(calls) == 1


@pytest.mark.parametrize("reply", [
    "[ID:0] [[B0]]前段。[[B1]]缺公式。[[B2]]后段。",
    "[ID:0] [[B0]]前段。[[B2]]后段。",
    "[ID:0] [[B0]]前段。[[B1]]甲。[[B1]]乙。[[B2]]后段。",
])
def test_repair_only_missing_piece_in_merged_unit(tmp_path, reply):
    calls = []
    def model(url, key, name, messages, **kwargs):
        calls.append(messages)
        return reply if len(calls) == 1 else "有效 [[EQ0]]。"
    blocks = [record("a", "Before."), record("b", "Use $y^2$."), record("c", "After.")]
    r = translate(tmp_path, blocks, model)["results"]
    assert [r[i]["text"] for i in "abc"] == ["前段。", "有效 $y^2$。", "后段。"]
    assert len(calls) == 2 and calls[1][-1]["content"] == "Use [[EQ0]]."
    assert all(v["cached"] for v in translate(tmp_path, blocks, model)["results"].values())
    assert len(calls) == 2


def test_cached_partial_survives_restart(tmp_path):
    calls = []
    def model(url, key, name, messages, **opts):
        calls.append(messages[-1]["content"])
        if len(calls) == 1:
            return "[ID:0] [[B0]]正确。"
        return "丢失标记" if len(calls) <= 3 else "[[EQ0]] 已修正。"
    blocks = [record("a", "First sentence."), record("b", "Next $p$.")]
    first = translate(tmp_path, blocks, model)["results"]
    assert "error" in first["b"] and first["a"]["text"] == "正确。"
    r = translate(tmp_path, blocks, model)["results"]
    assert r["a"]["cached"] and not r["b"]["cached"]
    assert r["b"]["text"] == "$p$ 已修正。"
    assert calls[1:] == ["Next [[EQ0]]."] * 3


def test_same_title_new_section_never_shares_target_or_neighbor(tmp_path):
    blocks = [record("h", "Results", "heading"), record("a", "Apples."),
              record("j", "Results", "heading"), record("b", "Oranges.")]
    calls = []
    def model(url, key, name, messages, **opts):
        p = messages[-1]["content"]
        if p.startswith("为一篇"):
            return '{"summary":"研究结果","terms":{}}'
        calls.append(p)
        return "[ID:0] 结果\n[ID:1] 水果。"
    r = translate(tmp_path, blocks, model, enhanced=True)
    assert len(calls) == 2 and "Oranges." not in calls[0] and "Apples." not in calls[1]
    assert all("text" in v for v in r["results"].values())


def test_context_length_follows_grammar():
    left = "The evidence is strong. " * 50
    left = left.strip()
    short = _neighbor(left, "We evaluate.", before=True)
    long = _neighbor(left, "These results indicate", before=True)
    linked = _neighbor(left[:-1], "and also", before=True)
    assert 0 < len(short) <= 125 < len(long) <= 300 < len(linked) <= 420
    assert len(_neighbor("This shows " * 70, "Independent.", before=False)) > 125


def test_custom_prompt_and_protocol_apply_and_invalidate(tmp_path):
    config = {"llm_prompt": "  将 grounding 统一译为指代定位  ", "llm_protocol": "responses"}
    saved = tr.save_settings(tmp_path, {**config, "llm_api_key": "dummy"})
    assert saved == tr.load_settings(tmp_path)
    assert saved["llm_prompt"] == config["llm_prompt"].strip()
    assert not any(s in saved["translation_profile"] for s in ["dummy", "grounding"])
    assert "translation_profile" not in json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))
    assert tr.profile(saved) == tr.profile({**saved, "llm_api_key":"other", "llm_concurrency":3})
    for key, value in [("llm_model","test"), ("llm_temperature", 1), ("llm_base_url","http://localhost"),
                       ("llm_protocol","chat"), ("llm_prompt","different"), ("llm_context_enabled",False)]:
        assert tr.profile(saved) != tr.profile({**saved, key:value})
    with pytest.raises(ValueError):
        tr.save_settings(tmp_path, {"llm_prompt": "x"*8001})
    with pytest.raises(ValueError):
        tr.save_settings(tmp_path, {"llm_protocol": "unknown"})
    assert tr.load_settings(tmp_path) == saved
    requests = []
    def model(url, key, name, messages, **opts):
        assert opts["protocol"] == "responses"
        assert messages[0]["role"] == "system"
        requests.append(messages)
        if messages[-1]["content"].startswith("为一篇"):
            return '{"summary":"定位研究。","terms":{"grounding":"接地"}}'
        return "[ID:0] 指代定位。"
    blocks = [record("a","Visual grounding.")]
    r = translate(tmp_path, blocks, model, enhanced=True, **config)
    assert len(requests) == 2 and saved["llm_prompt"] in requests[1][0]["content"]
    assert "接地" not in requests[1][-1]["content"] and r["context_review_count"] == 0
    translate(tmp_path, blocks, model, enhanced=True, **config)
    assert len(requests) == 2
    translate(tmp_path, blocks, model, enhanced=True, **{**config,"llm_prompt":"简短"})
    # Without a glossary override this same translation conflicts with the
    # automatic term. It should now trigger exactly one bounded review.
    assert len(requests) == 5
    assert "grounding→接地" in requests[3][-1]["content"]
    assert requests[4][-1]["content"].startswith("校对")
    assert "术语不一致" in requests[4][-1]["content"]


def test_context_overflow_and_auth_stop(tmp_path):
    blocks = [record("a", "Text one."),record("b", "Text two.",page=2)]
    calls = []
    def model(url, key, name, messages, **opts):
        calls.append(messages)
        if len(calls) == 1:
            raise TransportError("Too long", compact=True)
        return "短译文"
    r = translate(tmp_path, blocks, model)
    assert len(calls) == 3 and all("text" in v for v in r["results"].values())
    calls.clear()
    def denied(*args, **opts):
        calls.append(args)
        raise TransportError("unauthorized",status=401)
    r = translate(tmp_path, blocks, denied, enhanced=True)
    assert len(calls) == 1 and all("error" in v for v in r["results"].values())


def test_transient_limits_are_bounded(tmp_path):
    fail = TransportError("busy",status=429,retryable=True,delay=2)
    with patch("time.sleep") as pause:
        def model(*args, **kwargs):
            raise fail
        res = translate(tmp_path, [record("a","Test.")], model)
    assert pause.call_count == 2 and res["results"]["a"]["error"] == "busy"
