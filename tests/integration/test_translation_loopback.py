"""Exercise real HTTP, SSE, batch repair and cache reads without external traffic."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from threading import Thread

import pytest

from app.services import translator as tr


@pytest.fixture
def relay(monkeypatch):
    calls = []
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, status, data):
            content_type = "text/event-stream" if isinstance(data, bytes) else "application/json"
            payload = data if isinstance(data, bytes) else json.dumps(data).encode()
            self.send_response(status)
            self.send_header("Content-Type", content_type + "; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append((self.path, body))
            if body["model"] == "empty":
                return self.reply(200, {"error": {"code": "insufficient_quota", "message": "PRIVATE"}})
            if "temperature" in body:
                return self.reply(400, {"error": {"param": "temperature", "message": "unsupported"}})
            if not body.get("stream"):
                return self.reply(422, {"detail": "Streaming is required"})
            responses = self.path == "/v1/responses"
            prompt = (body["input"][-1]["content"][0]["text"] if responses
                      else body["messages"][-1]["content"])
            if "[[B0]]" in prompt:
                # This response deliberately omits B1.
                text = "[ID:0] [[B0]] 树提升采用 [[EQ0]]。"
            elif "[ID:0] Method" in prompt:
                text = "[ID:0] 方法\n[ID:1] 得分"
            else:
                text = "第二句已补译。"
            if responses:
                events = [{"type": "response.output_item.done", "item": {
                    "type": "message", "role": "assistant", "status": "completed",
                    "content": [{"type": "output_text", "text": text}]}}]
            else:
                events = [{"choices": [{"delta": {"reasoning_content": "PRIVATE"}}]},
                          {"choices": [{"delta": {"content": text[:4]}}]},
                          {"choices": [{"delta": {"content": text[4:]}, "finish_reason": "stop"}]}]
            wire = "\ufeff" + "".join("data: " + json.dumps(e, ensure_ascii=False) + "\r\n\r\n" for e in events)
            self.reply(200, (wire + "data: [DONE]\r\n\r\n").encode())

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as service:
        thread = Thread(target=service.serve_forever, kwargs={"poll_interval": .04}, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{service.server_port}/v1", calls
        finally:
            service.shutdown()
            thread.join(timeout=2)


@pytest.mark.parametrize("protocol, endpoint", [("chat", "/v1/chat/completions"), ("responses", "/v1/responses")])
def test_streamed_partial_paper_repairs_only_missing_text_and_reuses_cache(tmp_path, relay, protocol, endpoint):
    url, calls = relay
    blocks = [
        {"id": "a", "page": 1, "type": "paragraph", "content": {"text": "Tree boosting uses $x_1$."}},
        {"id": "b", "page": 1, "type": "paragraph", "content": {"text": "A second sentence."}},
        {"id": "c", "page": 1, "type": "table", "content": {"html":
            "<table><tbody><tr><th>Method</th><th>Score</th></tr><tr><td>42</td><td>99.2%</td></tr></tbody></table>"}},
    ]
    (tmp_path / "document.json").write_text(json.dumps({"blocks": blocks}), "utf-8")
    cfg = dict(llm_base_url=url, llm_model="local", llm_protocol=protocol, llm_temperature=.2,
               llm_concurrency=1, lang_to="zh", llm_glossary="tree boosting = 树提升\nabsent = 无关术语")
    cache = tr.TranslateCache(tmp_path / "cache")
    result = tr.translate_batch(tmp_path, ["a", "b", "c"], cfg, cache)["results"]
    assert result["a"]["text"] == "树提升采用 $x_1$。"
    assert result["b"]["text"] == "第二句已补译。"
    assert result["c"]["text"] == blocks[2]["content"]["html"].replace("Method", "方法").replace("Score", "得分")
    assert len(calls) == 5 and {path for path, _ in calls} == {endpoint}
    assert "树提升" in json.dumps(calls[2], ensure_ascii=False)
    assert "无关术语" not in json.dumps(calls, ensure_ascii=False)
    for _, body in calls[2:]:
        assert body["stream"] and "temperature" not in body
    retry = calls[3][1]
    assert (retry["input"][0]["content"][0]["text"] if protocol == "responses"
            else retry["messages"][-1]["content"]) == "A second sentence."
    again = tr.translate_batch(tmp_path, ["a", "b", "c"], cfg, tr.TranslateCache(tmp_path / "cache"))
    assert all(value["cached"] for value in again["results"].values()) and len(calls) == 5


def test_http_200_quota_failure_stops_without_echoing_diagnostics(tmp_path, relay):
    url, calls = relay
    blocks = [{"id": str(i), "type": "paragraph", "page": i, "content": {"text": "Long text. " * 125}}
              for i in range(4)]
    (tmp_path / "document.json").write_text(json.dumps({"blocks": blocks}), "utf-8")
    cfg = dict(llm_base_url=url, llm_model="empty", llm_concurrency=1, lang_to="zh")
    result = tr.translate_batch(tmp_path, [b["id"] for b in blocks], cfg, tr.TranslateCache(tmp_path / "cache"))
    assert len(calls) == 1 and len(result["results"]) == 4
    assert all("insufficient_quota" in r["error"] for r in result["results"].values())
    assert "PRIVATE" not in str(result)
