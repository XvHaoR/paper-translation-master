"""OpenAI-compatible text transport. Translation scheduling owns all content retries."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import hashlib
import http.client
import json
import math
import re
import ssl
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit, urlunsplit


class TransportError(ValueError):
    """A compact retry is appropriate for context overflow or truncated output."""

    def __init__(self, message: str, *, status: int | None = None, retryable: bool = False,
                 compact: bool = False, delay: float = 0):
        super().__init__(message)
        self.status = status
        self.compact = compact
        self.retryable = retryable or compact
        self.delay = delay


def validate_protocol(value: str) -> str:
    if value not in ("auto", "chat", "responses"):
        raise ValueError("翻译接口协议无效")
    return value


def validate_temperature(value) -> float:
    try:
        if isinstance(value, bool):
            raise ValueError
        number = float(value)
        if not math.isfinite(number) or not 0 <= number <= 2:
            raise ValueError
        return number
    except (TypeError, ValueError, OverflowError):
        raise ValueError("温度（Temperature）必须是 0 到 2 之间的数字") from None


def _endpoint(base_url: str, protocol: str) -> tuple[str, str]:
    validate_protocol(protocol)
    parts = urlsplit(base_url.strip())
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("翻译服务地址必须是 http(s) 地址")
    path = parts.path.rstrip("/")
    if not path and parts.hostname == "api.openai.com":
        path = "/v1"
    if parts.hostname == "api.deepseek.com" and path in ("/anthropic", "/anthropic/v1"):
        path = "/v1"
    elif "/anthropic" in path or path.endswith("/messages"):
        raise ValueError("此地址使用 Anthropic 协议，请填写服务商的 OpenAI 兼容地址")
    for suffix, detected in (("/chat/completions", "chat"), ("/responses", "responses")):
        if path.endswith(suffix):
            path = path[:-len(suffix)]
            if protocol == "auto":
                protocol = detected
            break
    if protocol == "auto":
        protocol = "chat"
    path += "/responses" if protocol == "responses" else "/chat/completions"
    return urlunsplit((parts.scheme, parts.netloc, path, parts.query, "")), protocol


def chat_url(base_url: str) -> str:
    return _endpoint(base_url, "chat")[0]


@dataclass
class _Compatibility:
    omit_temperature: bool = False
    stream: bool = False


@lru_cache(maxsize=128)
def _compatibility(endpoint_digest: bytes, model: str) -> _Compatibility:
    # Monotonic flags for this service process only. Do not persist URLs, credentials
    # or user prompts. Never serialize all concurrent batches behind a slow probe.
    return _Compatibility()


def _request_body(protocol: str, model: str, messages: list[dict]) -> dict:
    if protocol == "chat":
        return {"model": model, "messages": messages}
    instructions = [m["content"] for m in messages if m["role"] == "system"]
    return {
        "model": model, "store": False,
        "instructions": "\n\n".join(instructions) or "Follow the requested academic text task and output format.",
        "input": [{"role": m["role"], "content": [{"type": "input_text", "text": m["content"]}]}
                  for m in messages if m["role"] != "system"],
    }


def _truncated():
    return TransportError("模型输出达到长度限制，段落译文不完整", compact=True)


def _refused():
    return TransportError("翻译服务拒绝了此段内容")


def _final_text(data: dict, protocol: str) -> str:
    if not isinstance(data, dict) or data.get("error"):
        raise TransportError("翻译服务未返回有效译文，请检查接口协议")
    if protocol == "responses":
        if data.get("status") == "incomplete":
            if (data.get("incomplete_details") or {}).get("reason") == "max_output_tokens":
                raise _truncated()
            raise TransportError("Responses API 未完成翻译")
        if data.get("status") not in (None, "completed"):
            raise TransportError("Responses API 未完成翻译")
        output = data.get("output") or []
        content = [
            part for item in output
            if isinstance(item, dict) and item.get("type") == "message"
            and item.get("role", "assistant") == "assistant" and item.get("phase") != "commentary"
            for part in (item.get("content") or [])
        ] if output else data.get("output_text")
    else:
        if data.get("choices") == []:
            raise TransportError("模型返回了空的译文列表", retryable=True)
        try:
            choice = data["choices"][0]
            content = choice["message"].get("content")
        except (KeyError, IndexError, TypeError, AttributeError):
            raise TransportError("Chat Completions 返回格式不正确，请检查翻译接口协议") from None
        if choice.get("finish_reason") == "length":
            raise _truncated()
        if choice.get("finish_reason") == "content_filter" or choice["message"].get("refusal"):
            raise _refused()
    if isinstance(content, list):
        if any(isinstance(part, dict) and part.get("type") == "refusal" for part in content):
            raise _refused()
        content = "".join(part["text"] for part in content if isinstance(part, dict)
                          and part.get("type") in ("text", "output_text") and isinstance(part.get("text"), str))
    if isinstance(content, str):
        content = re.sub(r"^\s*(?:<think>.*?</think>\s*)+", "", content, flags=re.S | re.I).strip()
        if content and not content.lower().startswith("<think>"):
            return content
    raise TransportError("模型未返回最终译文", retryable=True)


def _read_stream(response, protocol: str) -> dict:
    """Only publish completed streams. Do not concatenate delta and final copies."""
    items, deltas = [], []
    for line in response:
        if not line.startswith(b"data:"):
            continue
        event = line[5:].strip()
        if not event:
            continue
        if event == b"[DONE]":
            if protocol == "chat":
                return {"choices": [{"message": {"content": "".join(deltas)}}]}
            break
        data = json.loads(event)
        kind = data.get("type")
        if data.get("error") or kind == "error":
            raise TransportError("翻译服务流式请求失败")
        if kind in ("response.refusal.delta", "response.refusal.done"):
            raise _refused()
        if protocol == "chat":
            for choice in data.get("choices") or []:
                if choice.get("index", 0) != 0:
                    continue
                delta = choice.get("delta") or {}
                if choice.get("finish_reason") == "length":
                    raise _truncated()
                if choice.get("finish_reason") == "content_filter" or delta.get("refusal"):
                    raise _refused()
                deltas.append(delta.get("content") or "")
                if choice.get("finish_reason") == "stop":
                    return {"choices": [{"message": {"content": "".join(deltas)}}]}
        elif kind == "response.output_item.done" and isinstance(data.get("item"), dict):
            items.append(data["item"])
        elif kind == "response.output_text.delta":
            deltas.append(data.get("delta") or "")
        elif kind in ("response.completed", "response.incomplete", "response.failed"):
            result = data.get("response") or {}
            result["status"] = kind.split(".", 1)[1]
            if not (result.get("output") or result.get("output_text")):
                if items:
                    result["output"] = items
                else:
                    result["output_text"] = "".join(deltas)
            return result
    raise TransportError("翻译服务在译文完成前中断", retryable=True)


def _provider_error(exc, api_key):
    raw = ""
    try:
        raw = exc.read(65536).decode(errors="replace")
        body = json.loads(raw)
        error = body.get("error") or body.get("detail") or body.get("message") or {}
        if not isinstance(error, dict):
            error = {"message": str(error)}
        detail = str(error.get("message") or "")
        param, code = str(error.get("param") or ""), str(error.get("code") or "")
    except (ValueError, AttributeError, OSError, http.client.IncompleteRead):
        detail, param, code = "", "", ""
    redacted = detail.replace(api_key, "[redacted]") if api_key else detail
    message = f"LLM HTTP {exc.code}: {redacted[:400] or http.client.responses.get(exc.code, '请求失败')}"
    # Plain-text relay errors may still tell us which parameter to omit.
    # Never put the raw response body in the reader's status or logs.
    hint = (code + " " + (detail or raw)).lower()
    compact = exc.code == 413 or (exc.code in (400, 422) and re.search(
        r"context[_ ]length|context window|maximum context|too many tokens|上下文过长", hint))
    retryable = exc.code in (408, 429, 500, 502, 503, 504) and not re.search(
        r"insufficient_quota|exceeded your current quota|insufficient balance|余额不足", hint)
    header = str((exc.headers or {}).get("Retry-After", ""))
    delay = int(header) if header.isdigit() and len(header) <= 8 else 0
    return TransportError(message, status=exc.code, compact=bool(compact),
                          retryable=retryable and delay <= 30, delay=min(delay, 30)), param.lower(), hint


def http_chat(base_url: str, api_key: str, model: str, messages: list[dict], timeout: int = 90, *,
              temperature: float | None = 0.2, protocol: str = "auto") -> str:
    """At most two compatibility adjustments. The caller decides content retries."""
    url, protocol = _endpoint(base_url, protocol)
    flags = _compatibility(hashlib.sha256(url.encode()).digest(), model)
    payload = _request_body(protocol, model, messages)
    if temperature is not None:
        payload["temperature"] = validate_temperature(temperature)
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    deadline = time.monotonic() + timeout
    while True:
        if flags.omit_temperature:
            payload.pop("temperature", None)
        if flags.stream:
            payload["stream"] = True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TransportError("翻译请求超时", retryable=True)
        req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=min(timeout, math.ceil(remaining))) as response:
                response_headers = getattr(response, "headers", {}) or {}
                content_type = response_headers.get("Content-Type") or response_headers.get("content-type", "")
                data = (_read_stream(response, protocol) if "text/event-stream" in content_type.lower()
                        else json.loads(response.read().decode("utf-8")))
            return _final_text(data, protocol)
        except urllib.error.HTTPError as exc:
            with exc:
                failure, param, hint = _provider_error(exc, api_key)
            if exc.code in (400, 422) and not failure.compact:
                if "temperature" in payload and (param == "temperature" or (not param and "temperature" in hint)):
                    flags.omit_temperature = True
                    continue
                if (not payload.get("stream") and "stream" in hint
                        and re.search(r"required|must|only", hint) and "false" not in hint):
                    flags.stream = True
                    continue
            raise failure from None
        except (json.JSONDecodeError, UnicodeDecodeError, http.client.IncompleteRead):
            raise TransportError("翻译服务响应不完整", retryable=True) from None
        except (AttributeError, TypeError, IndexError, KeyError):
            raise TransportError("翻译服务响应格式不正确，请检查接口协议") from None
        except (urllib.error.URLError, ConnectionError, TimeoutError, ssl.SSLError) as exc:
            reason = getattr(exc, "reason", exc)
            retryable = isinstance(reason, (ConnectionError, TimeoutError, ssl.SSLEOFError))
            raise TransportError("翻译服务连接失败，请检查接口地址、网络和代理", retryable=retryable) from None
