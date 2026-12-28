import json

import pytest

from app.services.translation_review import accepted_corrections, issues, review_prompt


def entry(key="a"):
    src = "Grounding accuracy was 80.5% [21–24] using [[EQ0]]."
    dst = "使用 [[EQ0]] 的定位准确率为 85% [21–24]。"
    terms = {"grounding": "定位"}
    return dict(id=key, source=src, translated=dst, terms=terms,
                issues=issues(src, dst, terms, "zh"))


@pytest.mark.parametrize("src,dst", [
    ("12,345 samples in January and October 2025.", "2025 年 1 月和 10 月的 12345 个样本。"),
    ("Rates were 80% and 80.0% [5, 8–10].", "比例均为 80％［5，8-10］。"),
    ("Twenty-four of the seven groups.", "7 组中的 24 项。"),
    ("1.8 billion, 330K, and 52–76 thousand.", "18 亿、33 万及 5.2 万到 7.6 万。"),
    ("We used 2 sets with [[EQ1]] and [[EQ0]].", "使用两组数据和 [[EQ1]]、[[EQ0]]。"),
    ("We evaluated previous findings.", "我们评估了先前的发现。"),
])
def test_expected_notation_changes(src, dst):
    assert issues(src, dst, {"IoU": "交并比"}, "zh-CN") == []


@pytest.mark.parametrize("src,dst,problem", [
    ("Accuracy 42%.", "准确率 42。", "数值或百分比不符"),
    ("Value −0.5.", "取值 0.5。", "数值或百分比不符"),
    ("Value 48.", "取值 48 和 50。", "数值或百分比不符"),
    ("See [31], [132].", "参见 [31]。", "引文编号不符"),
    ("Model [[EQ1]].", "模型 [[EQ0]]。", "公式标记不符"),
    ("Visual grounding.", "视觉定向。", "术语不一致：visual grounding"),
    ("We found a difference.", "这次测试得出的差异非常显著。" * 2, "疑似重复"),
    ("We found a difference in our measurements across the population. " * 3, "发现差异。", "疑似漏译"),
])
def test_anomalies(src, dst, problem):
    assert problem in issues(src, dst, {"visual grounding": "视觉定位"}, "zh")


def test_untranslated_prose_and_different_target_language():
    src = "We report the results of a held out experiment."
    assert "疑似未译" in issues(src, src, {}, "zh")
    assert not issues(src, src, {}, "en")


def test_prompt_and_correction_are_id_scoped():
    items = [entry("a"), entry("b")]
    items[0]["unrelated"] = "not included"
    prompt = review_prompt(items, "zh")
    assert "not included" not in prompt
    assert json.loads(prompt.split("\n", 1)[1])[1] == items[1]
    good = "使用 [[EQ0]] 的定位准确率为 80.5% [21–24]。"
    reply = json.dumps({"b": good, "unknown": good, "a": ""})
    assert accepted_corrections(reply, items, "zh") == {"b": good}


@pytest.mark.parametrize("value", [
    None, [], {}, "使用 [[EQ0]] 的定位准确率为 85% [21–24]。",
    "使用 [[EQ0]] 的定位准确率为 80.5% [21–23]。",
    "使用 [[EQ0]] 的定向准确率为 80.5% [21–24]。",
    "使用 [[EQ0]] 的定位准确率为 80.5% [21–24]。另有 47 个样本。",
    "定位准确率为 80.5% [21–24]。",
    "使用 [[EQ0]][[EQ0]] 的定位准确率为 80.5% [21–24]。",
    "使用 [[EQ0]][[B0]] 的定位准确率为 80.5% [21–24]。",
    "使用 [[EQ0]] 的定位准确率为 80.5% [21–24]。https://example.org",
    "<b>使用 [[EQ0]] 的定位准确率为 80.5% [21–24]。</b>",
])
def test_reject_new_problems(value):
    assert not accepted_corrections(json.dumps({"a": value}), [entry()], "zh")


def test_reject_truncated_edit_even_if_numbers_match():
    item = entry()
    item["translated"] += "这是在相同的实验条件下统计的结果，包含所有基线方法的对照测试结果。"
    item["source"] += "All baselines were included in the same evaluation setting."
    reply = {"a": "使用 [[EQ0]] 的定位准确率为 80.5% [21–24]。"}
    assert not accepted_corrections(json.dumps(reply), [item], "zh")


def test_reject_malformed_json_and_duplicate_ids():
    good = "使用 [[EQ0]] 的定位准确率为 80.5% [21–24]。"
    for raw in ("", "{", "[]", "null", '{"a":"bad","a":"' + good + '"}'):
        assert not accepted_corrections(raw, [entry()], "zh")
