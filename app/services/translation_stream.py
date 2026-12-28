"""Collect only final message text from compatible translation relays."""
from __future__ import annotations

import json


class InterruptedStream(ValueError):
    pass


class ReplyError(ValueError):
    """Only surface known error codes. Relay diagnostics can echo inputs or credentials."""

    def __init__(self, data):
        error = data.get("error") or data
        safe_codes = {
            "insufficient_quota", "insufficient_balance", "billing_hard_limit_reached",
            "invalid_api_key", "authentication_error", "model_not_found", "permission_denied",
            "server_error", "overloaded_error", "rate_limit_exceeded", "rate_limit_error",
            "service_unavailable", "timeout", "context_length_exceeded",
            "max_output_tokens", "content_filter", "invalid_request_error",
        }
        self.code = ""
        if isinstance(error, dict):
            for attr in ("code", "type"):
                value = error.get(attr)
                if isinstance(value, str) and value.lower() in safe_codes:
                    self.code = value.lower()
                    break
        super().__init__("翻译服务返回错误" + (f"（{self.code}）" if self.code else ""))


def _events(response):
    for line in response:
        line = line.removeprefix(b"\xef\xbb\xbf").lstrip()
        if not line.startswith(b"data:"):
            continue
        payload = line[5:].strip()
        if payload == b"[DONE]":
            yield None
            return
        if not payload:
            continue
        data = json.loads(payload)
        if not isinstance(data, dict):
            raise InterruptedStream("翻译服务的流式响应格式无效")
        if data.get("type") == "error" or data.get("error"):
            raise ReplyError(data)
        yield data


def chat_stream(response) -> dict:
    content = []
    refusal = False
    finish = None
    for event in _events(response):
        if event is None:
            finish = finish or "stop"
            break
        for choice in event.get("choices") or ():
            if not isinstance(choice, dict) or choice.get("index", 0) != 0:
                continue
            delta = choice.get("delta") or choice.get("message") or {}
            if not isinstance(delta, dict):
                raise InterruptedStream("翻译流的消息格式无效")
            refusal |= bool(delta.get("refusal"))
            # Never treat reasoning_content, tools or progress messages as output.
            value = delta.get("content")
            if isinstance(value, str):
                content.append({"type": "text", "text": value})
            elif isinstance(value, list):
                content.extend(value)
            if choice.get("finish_reason"):
                finish = choice["finish_reason"]
        if finish:
            break
    if not finish:
        raise InterruptedStream("Chat Completions 流在译文完成前中断")
    return {"choices": [{"finish_reason": finish,
                         "message": {"content": content, "refusal": refusal}}]}


def responses_stream(response) -> dict:
    items, pieces = {}, {}
    done, finalized = set(), set()
    for event in _events(response):
        if event is None:
            # Some relays replace the completion event with [DONE]. Require
            # explicit final text events for all parts in this case.
            # A final message object may replace individual output_text.done
            # events. A bare delta or an unfinished item still is not enough.
            if (not (pieces or finalized)
                    or any(key not in done and key[0] not in finalized for key in pieces)
                    or any(item.get("type") == "message" and n not in finalized
                           and not any(i == n for i, _ in done) for n, item in items.items())):
                break
            event = {"type": "response.completed"}
        kind = event.get("type")
        index = event.get("output_index", 0)
        if not isinstance(index, int) or index < 0:
            raise InterruptedStream("Responses API 流的消息序号无效")
        if kind in {"response.output_item.added", "response.output_item.done"}:
            item = event.get("item")
            if isinstance(item, dict):
                if "output_index" not in event and kind == "response.output_item.done" and index in items:
                    if items[index].get("id") and items[index].get("id") != item.get("id"):
                        index = max(items) + 1
                items[index] = {**items.get(index, {}), **item}
                if (kind.endswith(".done") and item.get("type") == "message"
                        and item.get("content") and item.get("status", "completed") == "completed"):
                    finalized.add(index)
        elif kind in {"response.output_text.delta", "response.output_text.done"}:
            part = event.get("content_index", 0)
            if not isinstance(part, int) or part < 0:
                raise InterruptedStream("Responses API 流的文本序号无效")
            key = index, part
            if kind.endswith(".done") and isinstance(event.get("text"), str):
                pieces[key] = [event["text"]]
                done.add(key)
            elif isinstance(event.get("delta"), str) and key not in done:
                pieces.setdefault(key, []).append(event["delta"])
        elif kind in {"response.refusal.delta", "response.refusal.done"}:
            raise ValueError("翻译服务拒绝了此段内容")
        elif kind in {"response.completed", "response.incomplete", "response.failed"}:
            result = event.get("response") or {}
            if not isinstance(result, dict):
                raise InterruptedStream("Responses API 流的结束标记无效")
            if kind != "response.completed":
                result["status"] = kind.split(".", 1)[1]
            else:
                result.setdefault("status", "completed")
            if not (result.get("output") or result.get("output_text")):
                output = []
                for n in sorted(set(items) | {key[0] for key in pieces}):
                    item = items.get(n, {"type": "message", "role": "assistant"})
                    if item.get("type") == "message" and not item.get("content"):
                        item["content"] = [{"type": "output_text", "text": "".join(pieces[k])}
                                           for k in sorted(pieces) if k[0] == n]
                    output.append(item)
                result["output"] = output
            return result
    raise InterruptedStream("Responses API 流在译文完成前中断")
