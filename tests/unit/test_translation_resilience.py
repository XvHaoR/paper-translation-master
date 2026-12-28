"""No credentials or network. Exercise provider replies at the wire and block levels."""
import io
import json

import pytest

from app.services import translator as tr
from app.services.translation_glossary import Glossary, parse_glossary
from app.services.translation_segments import protect, restore, review_translation, split_source, stitch


def test_numeric_review_understands_quantity_words_but_catches_wrong_scale():
    english = "Top-10. 10 million records, 10M instances, 1.7 billion events, 16bit, 10x, 2.2x, 320GB."
    zh = "排名前十，1000 万条数据，1000万条实例，17 亿次，16位，10倍，2.2 倍，320 GB。"
    assert not review_translation(english, zh, "zh")
    assert review_translation(english, zh.replace("17 亿", "17 万"), "zh")
    assert not review_translation("Temperature 300 K, distance 20 km.", "温度 300 K，距离 20 千米。", "zh")
    assert not review_translation("2.5 million observations.", "250萬次觀測。", "zh-TW")
    assert not review_translation("10M instances in the first ten days", "前十天的 10M 条实例", "zh")
    assert review_translation("100ppm", "105 ppm", "zh")
    assert review_translation("5 million units", "5 units", "en")


CFG = {"llm_model":"sample", "llm_base_url":"http://127.0.0.1:1/v1", "lang_to":"zh", "llm_concurrency":1}


def data(root, *texts):
    blocks = [{"id":f"b{i}","type":"paragraph","page":1,"content":{"text":text}} for i,text in enumerate(texts)]
    (root / "document.json").write_text(json.dumps({"document":{"id":"paper"},"blocks":blocks}),"utf-8")
    return [b["id"] for b in blocks]


def stream(*events, end=False):
    raw = "".join("data: "+json.dumps(item)+"\n\n" for item in events)
    return io.BytesIO((raw + ("data: [DONE]\n\n" if end else "")).encode())


def test_ambiguous_batch_and_boundary_numbers_are_not_cached():
    assert tr.parse_batch_output("[ID:1] ok\n[ID:0] echo\n[ID:0] ambiguous",2)=={1:"ok"}
    assert tr.split_unit_output("[[B0]] x [[B0]] y [[B1]] good",2)=={1:"good"}
    assert tr.parse_batch_output("[ID:"+"9"*5000+"] x", 2)=={}


def test_broken_stream_never_publishes_partial_or_private_text():
    complete = {"type": "response.output_item.done", "output_index": 0,
                "item": {"type": "message", "content": [{"type": "output_text", "text": "译文"}]}}
    partial = {"type": "response.output_text.delta", "output_index": 1, "delta": "不完整"}
    with pytest.raises(tr._RecoverableError):
        tr._read_response_stream(stream(complete, partial, end=True))
    with pytest.raises(tr._RecoverableError):
        tr._final_text({"status": "completed", "output": [
            dict(complete["item"], status="incomplete")]}, "responses")
    with pytest.raises(ValueError, match="invalid_api_key") as exc:
        tr._read_response_stream(stream({"type": "error", "code": "invalid_api_key", "message": "SECRET"}))
    assert "SECRET" not in str(exc.value)
    with pytest.raises(ValueError):
        tr._final_text({"status": "incomplete", "incomplete_details": "other"}, "responses")


def test_transient_200_error_discards_earlier_events_and_retries(monkeypatch):
    events = [
        stream({"choices": [{"delta": {"content": "残缺"}}]},
               {"error": {"type": "server_error"}}),
        stream({"choices": [{"delta": {"content": "完整"}, "finish_reason": "stop"}]}),
    ]
    monkeypatch.setattr(tr, "_open_chat_request", lambda *a, **kw: events.pop(0))
    delays = []
    monkeypatch.setattr(tr.time, "sleep", delays.append)
    assert tr.http_chat("http://local.test", "", "m", []) == "完整"
    assert delays == [.4] and not events


def test_streaming_chat_does_not_include_reasoning_or_publish_truncation():
    event = lambda delta,finish=None: {"choices":[{"index":0,"delta":delta,"finish_reason":finish}]}
    chunks = [event({"reasoning_content":"private"}),event({"content":"最终"}),event({"content":"结果"})]
    read = lambda source: tr._final_text(tr._read_response_stream(source,"chat"),"chat")
    assert read(stream(*chunks,end=True))=="最终结果"
    assert read(stream(*chunks,event({},"stop")))=="最终结果"
    with pytest.raises(tr._RecoverableError):
        read(stream(*chunks))
    with pytest.raises(tr._RecoverableError):
        read(stream(*chunks,event({},"length")))


def test_streaming_responses_cumulative_done_ignores_intermediate_text():
    events = [
        {"type":"response.output_item.added","output_index":0,"item":{"type":"message","phase":"commentary"}},
        {"type":"response.output_text.delta","output_index":0,"delta":"working"},
        {"type":"response.output_text.delta","output_index":1,"delta":"部分"},
        {"type":"response.output_text.done","output_index":1,"text":"完整译文"}]
    read = lambda source: tr._final_text(tr._read_response_stream(source,"responses"),"responses")
    with pytest.raises(tr._RecoverableError):
        read(stream(*events,end=True))
    assert read(stream(*events,{"type":"response.completed","response":{}}))=="完整译文"


def test_source_reserved_numbers_not_confused_with_real_protocol(tmp_path):
    one, two = "A [[B1]] $L(x)$ [ID:1] and [[EQ1]].", "Contact a@b.edu about " + chr(96)+"x_y"+chr(96)
    keys=data(tmp_path,one,two)
    sent=[]
    def reply(*args,**kwargs):
        prompt=args[3][-1]["content"]
        sent.append(prompt)
        text=prompt.split("\n[ID:0] ")[-1].split("\n请把每条")[0]
        return "[ID:0] "+text.replace("Contact","联系")
    results=tr.translate_batch(tmp_path,keys,CFG,tr.TranslateCache(tmp_path/"cache.json"),reply)["results"]
    assert len(sent)==1 and "[[B0]]" in sent[0]
    assert results["b0"]["text"]==one and results["b1"]["text"]==two.replace("Contact","联系")


def test_glossary_longest_match_uppercase_and_config_privacy(tmp_path):
    terms="gradient = 梯度\ngradient boosting = 梯度提升\nAI = 人工智能\nCO = 一氧化碳\nunrelated = secret"
    cfg={**CFG,"llm_glossary":terms}
    glossary=Glossary.from_settings(cfg)
    prompt=glossary.prompt("Gradient  BOOSTING and AI.  ai co mail")
    assert "梯度提升" in prompt and '"梯度"' not in prompt and "人工智能" in prompt
    assert "一氧化碳" not in prompt and "secret" not in prompt
    assert not glossary.prompt("AIR and CO2")
    assert "secret" not in json.dumps(tr.translation_profile(cfg))
    with pytest.raises(ValueError,match="第 2 行"):
        parse_glossary("a = b\na = c")
    with pytest.raises(ValueError):
        parse_glossary("x = [[EQ12]]")
    tr.save_settings(tmp_path,cfg)
    assert tr.load_settings(tmp_path)["llm_glossary"]==terms
    keys=data(tmp_path,"Gradient boosting was used.")
    seen=[]
    def reply(*args,**kwargs):
        seen.append(args[3]);return "[ID:0] 使用了梯度提升。"
    for options in (cfg,cfg,CFG):
        tr.translate_batch(tmp_path,keys,options,tr.TranslateCache(tmp_path/"cache.json"),reply)
    assert len(seen)==2 and "梯度提升" in seen[0][0]["content"] and "secret" not in str(seen)
    assert "梯度提升" not in str(seen[1])


def test_split_is_lossless_and_never_breaks_protected_science():
    tex=r"$\sum_{i=1}^{n} x_i \times \mathrm{const}$"
    source="  We used Fig. 1. A variable "+tex+" and DOI 10.1234/test-ID. Next.\n\n后面还有中文内容。"
    parts=split_source(source,25)
    assert "".join(parts)==source
    assert any(tex in p for p in parts) and any("10.1234/test-ID" in p for p in parts)
    assert restore(*protect(source))==source
    assert stitch(["A. ","B.\n\n","C."],["甲。","乙。","丙。"],"zh")=="甲。乙。\n\n丙。"
    assert stitch(["A. ","B."],["One.","Two."],"en")=="One. Two."
    assert "".join(split_source("连续文字"*70,20))=="连续文字"*70


def test_long_block_reuses_completed_fragments_after_interruption(tmp_path):
    sample=" ".join("Sentence number %d with some additional text." % i for i in range(100))
    ids=data(tmp_path,sample)
    chunks=split_source(sample,tr._SEGMENT_MAX_CHARS)
    assert len(chunks)>=3
    calls=[]
    def send(*args,**kwargs):
        body=args[3][-1]["content"]
        assert len(body)<=tr._SEGMENT_MAX_CHARS
        calls.append(body)
        if len(calls)==2: raise ValueError("paused")
        return "片段"+str(chunks.index(next(p for p in chunks if p.strip()==body)))+"。"
    def run():
        return tr.translate_batch(tmp_path,ids,CFG,tr.TranslateCache(tmp_path/"cache.json"),send)["results"]["b0"]
    assert "error" in run()
    assert run()["text"]=="".join("片段"+str(i)+"。" for i in range(len(chunks)))
    assert run()["cached"] and len(calls)==len(chunks)+1 and calls[0] not in calls[1:]


def test_context_window_too_small_splits_only_the_affected_request(tmp_path):
    ids=data(tmp_path,"We conducted two repeated measurements. "*25)
    sizes=[]
    def respond(*args,**kwargs):
        body=args[3][-1]["content"]
        sizes.append(len(body))
        if len(body)>560: raise ValueError("LLM HTTP 400: context_length_exceeded")
        return "分段译文。"
    result=tr.translate_batch(tmp_path,ids,CFG,tr.TranslateCache(tmp_path/"cache.json"),respond)["results"]
    assert result["b0"]["text"]=="分段译文。分段译文。"
    assert len(sizes)==4


def test_permanent_provider_error_does_not_request_every_block(tmp_path):
    ids=data(tmp_path,*["Sample " *180 for _ in range(8)])
    calls=[]
    def fail(*a,**kw):
        calls.append(1);raise ValueError("LLM HTTP 429: insufficient_quota")
    result=tr.translate_batch(tmp_path,ids,CFG,tr.TranslateCache(tmp_path/"cache.json"),fail)
    assert len(calls)==1 and all("error" in b for b in result["results"].values())


def test_fullwidth_literal_markers_and_technical_urls_are_shielded():
    value = "［ ID：１２ ］ 【【 B ０ 】】 [[ EQ 0 ]] https://example.test/path。还有内容"
    masked, slots = protect(value)
    assert len(slots) == 4 and masked.endswith("。还有内容")
    assert restore(tr._normalize_tokens(masked), slots) == value


def test_verbatim_english_body_is_repaired_once_and_only_for_chinese(tmp_path):
    source = "We used an independent set of test observations to study the differences between local and global estimates."
    keys = data(tmp_path, source)
    calls = []
    def send(*a,**kw):
        calls.append(a[3])
        return "我们使用独立观测样本分析差异。" if len(calls)==2 else "[ID:0] "+source
    def run(cfg):
        return tr.translate_batch(tmp_path,keys,cfg,tr.TranslateCache(tmp_path/"cache"),send)["results"]["b0"]
    assert run(CFG)["text"].startswith("我们") and run(CFG)["cached"]
    assert len(calls)==2 and run({**CFG,"lang_to":"en"})["text"]==source
    assert len(calls)==3


def test_relay_negotiation_reused_in_same_paper_only(tmp_path,monkeypatch):
    import urllib.error
    ids=data(tmp_path,"Alpha "*205,"Beta "*245)
    requests=[]
    def relay(req, *, timeout):
        payload=json.loads(req.data)
        requests.append(payload)
        detail = ("temperature unsupported" if "temperature" in payload else
                  "stream is required" if not payload.get("stream") else "")
        if detail:
            body=json.dumps({"error":{"message":detail}}).encode()
            raise urllib.error.HTTPError(req.full_url,400,"format",{},io.BytesIO(body))
        return stream({"choices":[{"delta":{"content":"[ID:0] 结果"},"finish_reason":"stop"}]})
    monkeypatch.setattr(tr,"_open_chat_request",relay)
    for cycle in range(2):
        result=tr.translate_batch(tmp_path,ids,{**CFG,"llm_temperature":.1},
                      tr.TranslateCache(tmp_path/("cache"+str(cycle))))["results"]
        assert [v["text"] for v in result.values()]==["结果","结果"]
        assert len(requests)==(cycle+1)*4
        assert "temperature" in requests[-4] and requests[-1]["stream"] and "temperature" not in requests[-1]


def test_long_retry_after_does_not_send_rest_of_document(tmp_path,monkeypatch):
    import urllib.error
    ids=data(tmp_path,*["Page text "*160]*4)
    calls=[]
    def stop(req, *, timeout):
        calls.append(1)
        raise urllib.error.HTTPError(req.full_url,429,"Busy",{"Retry-After":"180"},io.BytesIO(b"{}"))
    monkeypatch.setattr(tr,"_open_chat_request",stop)
    result=tr.translate_batch(tmp_path,ids,CFG,tr.TranslateCache(tmp_path/"cache"))["results"]
    assert len(calls)==1 and all("429" in row["error"] for row in result.values())


def test_number_review_ignores_formatting_and_does_not_replace_values():
    source="The model gave −0.35 and 12.5% at 1,400 sites [31, 34] $x_2=15$."
    assert not review_translation(source,"模型在1400个站点得出 -0.35 和 12.5 %。","zh")
    assert "12.5%" in review_translation(source,"模型在1400个站点得出 -0.35 和 15.2%。","zh")[0]
    assert review_translation("The full report examines the effects of daily noise and rainfall on small samples in repeated runs.",
                              "The full report examines the effects.","zh")
