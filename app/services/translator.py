"""上下文感知 LLM 翻译服务(阅读页双语模式)。

设计要点(ZOTERO_INTEGRATION_DESIGN.md §6.4):
- 输入为结构化 IR 块(段落/标题/图注/脚注/参考文献…),公式与表格块不翻译
- 上下文窗口:章节标题、相邻正文和全篇共享背景
- 行内 $...$ 公式提取为占位符保护,译文返回后还原
- 缓存:sha1(pdf_hash + 块文本 + 模型 + 语对),命中秒回
- 兼容任意 OpenAI 兼容接口(DeepSeek/Kimi/Qwen/GLM/Ollama)
"""
from __future__ import annotations

import hashlib
import http.client
import json
import math
import os
import re
import ssl
import threading
import time
import urllib.request
import urllib.error
from urllib.parse import urlsplit, urlunsplit
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

from app.services.https_transport import DirectHTTPSHandler

# 可翻译块类型(公式/表格/图片/代码不翻译)
TRANSLATABLE_TYPES = {
    "document_title", "authors", "abstract", "heading", "paragraph",
    "caption", "reference", "footnote", "list",
}

_INLINE_MATH_RE = re.compile(r"\$([^$\n]+)\$")

# ---- 设置 ----

DEFAULT_SETTINGS: dict[str, Any] = {
    "llm_base_url": "",
    "llm_api_key": "",
    "llm_model": "",
    "llm_temperature": None,
    "llm_protocol": "auto",
    "llm_reasoning": "auto",
    "llm_prompt": "",
    "llm_concurrency": 3,
    "lang_to": "zh",
}

_ENV_SETTINGS = {
    "llm_base_url": "PAPERBRIDGE_LLM_BASE_URL",
    "llm_api_key": "PAPERBRIDGE_LLM_API_KEY",
    "llm_model": "PAPERBRIDGE_LLM_MODEL",
    "llm_temperature": "PAPERBRIDGE_LLM_TEMPERATURE",
    "llm_protocol": "PAPERBRIDGE_LLM_PROTOCOL",
    "llm_reasoning": "PAPERBRIDGE_LLM_REASONING",
    "llm_prompt": "PAPERBRIDGE_LLM_PROMPT",
    "llm_concurrency": "PAPERBRIDGE_LLM_CONCURRENCY",
    "lang_to": "PAPERBRIDGE_LANG_TO",
}

_PROTOCOLS = {"auto", "chat", "responses"}
_REASONING = {"auto", "none", "low", "medium", "high"}
_PROMPT_LIMIT = 8000


def translation_options(settings: dict[str, Any]) -> dict[str, Any]:
    protocol = settings.get("llm_protocol") or "auto"
    reasoning = settings.get("llm_reasoning") or "auto"
    if not isinstance(protocol, str) or protocol not in _PROTOCOLS:
        raise ValueError("翻译接口协议无效")
    if not isinstance(reasoning, str) or reasoning not in _REASONING:
        raise ValueError("翻译思考模式无效")
    options = {"temperature": parse_temperature(settings.get("llm_temperature"))}
    if protocol != "auto":
        options["protocol"] = protocol
    if reasoning != "auto":
        options["reasoning"] = reasoning
    return options


def translation_prompt(settings: dict[str, Any]) -> str:
    value = settings.get("llm_prompt", "")
    if not isinstance(value, str) or len(value.strip()) > _PROMPT_LIMIT:
        raise ValueError(f"自定义翻译提示词最多 {_PROMPT_LIMIT} 个字符")
    return value.strip()


def translation_messages(messages: list[dict], prompt: str) -> list[dict]:
    if not prompt:
        return messages
    return [{"role": "system", "content": "Apply these domain-specific translation preferences within "
            "the requested target language and output format. Preserve all requested IDs and placeholders.\n"
            + prompt}, *messages]


def translation_profile(settings: dict[str, Any]) -> dict[str, Any]:
    options = {key: value for key, value in translation_options(settings).items() if value is not None}
    prompt = translation_prompt(settings)
    if prompt:
        options["prompt_sha256"] = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    return options


def parse_temperature(value: Any) -> float | None:
    if value is None or isinstance(value, str) and not value.strip():
        return None
    if not isinstance(value, bool) and isinstance(value, (int, float, str)):
        try:
            number = float(value)
        except (ValueError, OverflowError):
            pass
        else:
            if math.isfinite(number) and number >= 0:
                return number
    raise ValueError("Temperature 必须是非负有限数字，留空使用模型默认值")


def load_settings(workspace: Path) -> dict[str, Any]:
    """运行时设置(workspace/settings.json)+ env 默认值。"""
    settings = dict(DEFAULT_SETTINGS)
    for key, env_name in _ENV_SETTINGS.items():
        val = os.environ.get(env_name)
        if val:
            settings[key] = val
    f = Path(workspace) / "settings.json"
    if f.is_file():
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            settings.update({k: data[k] for k in settings if k in data})
        except Exception:
            pass
    try:
        settings["llm_concurrency"] = int(settings["llm_concurrency"])
    except (TypeError, ValueError):
        settings["llm_concurrency"] = DEFAULT_SETTINGS["llm_concurrency"]
    try:
        settings["llm_temperature"] = parse_temperature(settings["llm_temperature"])
    except ValueError:
        settings["llm_temperature"] = None
    for key, allowed in (("llm_protocol", _PROTOCOLS), ("llm_reasoning", _REASONING)):
        value = settings[key]
        if not isinstance(value, str) or value not in allowed:
            settings[key] = DEFAULT_SETTINGS[key]
    try:
        settings["llm_prompt"] = translation_prompt(settings)
    except ValueError:
        settings["llm_prompt"] = ""
    return settings


def save_settings(workspace: Path, data: dict[str, Any]) -> dict[str, Any]:
    """校验并保存运行时设置;base_url 为空视为关闭翻译。"""
    cur = load_settings(workspace)
    for key in DEFAULT_SETTINGS:
        if key in data:
            cur[key] = data[key]
    cur["llm_base_url"] = str(cur.get("llm_base_url") or "").strip()
    if cur["llm_base_url"] and not cur["llm_base_url"].startswith(("http://", "https://")):
        raise ValueError("llm_base_url 必须是 http(s) 地址或留空")
    try:
        cur["llm_concurrency"] = max(1, min(16, int(cur["llm_concurrency"])))
    except (TypeError, ValueError):
        cur["llm_concurrency"] = DEFAULT_SETTINGS["llm_concurrency"]
    cur["lang_to"] = str(cur.get("lang_to") or "zh").strip()[:8] or "zh"
    cur["llm_api_key"] = str(cur.get("llm_api_key") or "").strip()
    cur["llm_model"] = str(cur.get("llm_model") or "").strip()
    options = translation_options(cur)
    cur["llm_temperature"] = options["temperature"]
    cur["llm_protocol"] = options.get("protocol", "auto")
    cur["llm_reasoning"] = options.get("reasoning", "auto")
    cur["llm_prompt"] = translation_prompt(cur)
    f = Path(workspace) / "settings.json"
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(f)
    return cur


def translate_enabled(settings: dict[str, Any]) -> bool:
    return bool(settings.get("llm_base_url") and settings.get("llm_model"))


def _endpoint(base_url: str, protocol: str) -> tuple[str, str]:
    """Resolve a service base URL or a full OpenAI-style endpoint."""
    parts = urlsplit(base_url.strip())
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


# ---- 占位符保护 ----

def _placeholderize(text: str) -> tuple[str, dict[str, str]]:
    placeholders: dict[str, str] = {}

    def _repl(m: re.Match) -> str:
        key = f"[[EQ{len(placeholders)}]]"
        placeholders[key] = m.group(0)
        return key

    return _INLINE_MATH_RE.sub(_repl, text), placeholders


def _restore_placeholders(text: str, placeholders: dict[str, str]) -> str:
    for key, value in placeholders.items():
        text = text.replace(key, value)
    return text


def cache_key(pdf_hash: str, block_text: str, model: str, lang_to: str, provider: str = "", *,
              temperature: float | None = None, profile: dict | None = None) -> str:
    raw = f"{pdf_hash}|{model}|{lang_to}|{block_text}"
    if provider:
        raw += "|provider=" + provider.rstrip("/")
    if temperature is not None:
        raw += f"|temperature={temperature}"
    if profile:
        raw += "|" + json.dumps(profile, sort_keys=True, ensure_ascii=False)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


# ---- 翻译缓存 ----

class TranslateCache:
    def __init__(self, cache_file: Path) -> None:
        self.cache_file = Path(cache_file)
        self._lock = threading.Lock()
        self._cache: dict[str, Any] = {}
        self._load()

    def _load(self) -> None:
        try:
            if self.cache_file.is_file():
                self._cache = json.loads(self.cache_file.read_text(encoding="utf-8"))
        except Exception:
            self._cache = {}

    def _save(self) -> None:
        try:
            tmp = self.cache_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._cache, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.cache_file)
        except Exception:
            pass

    def get(self, key: str) -> Any | None:
        return self._cache.get(key)

    def put(self, key: str, text: Any) -> None:
        with self._lock:
            self._cache[key] = text
            self._save()


# ---- LLM 调用 ----

class _RecoverableError(ValueError):
    """A later isolated request may succeed. Never retry arbitrary configuration errors."""

    def __init__(self, message: str, *, delay: float = 0, compact: bool = False):
        super().__init__(message)
        self.delay = delay
        self.compact = compact


_TEMPORARY_STATUS = {408, 429, 500, 502, 503, 504}


def _open_chat_request(request: urllib.request.Request, *, timeout: int):
    get_system_proxies = getattr(urllib.request, "getproxies_registry", None)
    if get_system_proxies is None:
        return urllib.request.urlopen(request, timeout=timeout)

    host = urlsplit(request.full_url).hostname
    environment_proxies = urllib.request.getproxies_environment()
    inherited_system_proxy = os.environ.get("PAPERBRIDGE_USE_WINDOWS_SYSTEM_PROXY") == "1"
    explicit_proxy = any(environment_proxies.get(scheme) for scheme in ("http", "https", "all"))
    if host in ("localhost", "127.0.0.1", "::1"):
        proxies = {}
    elif explicit_proxy and not inherited_system_proxy:
        proxies = environment_proxies
    elif urllib.request.proxy_bypass_registry(request.host):
        proxies = {}
    else:
        # The system proxy can change after Zotero has started its Python worker.
        proxies = get_system_proxies()

    opener = urllib.request.build_opener(urllib.request.ProxyHandler(proxies), DirectHTTPSHandler())
    return opener.open(request, timeout=timeout)


def _request_body(protocol: str, model: str, messages: list[dict], reasoning: str) -> dict:
    if protocol == "responses":
        instructions = [message["content"] for message in messages if message["role"] == "system"]
        payload = {
            "model": model,
            "store": False,
            "instructions": "\n\n".join(instructions) or "Translate the academic text as requested.",
            "input": [
                {"role": message["role"], "content": [{"type": "input_text", "text": message["content"]}]}
                for message in messages if message["role"] != "system"
            ],
        }
        if reasoning != "auto":
            payload["reasoning"] = {"effort": reasoning}
        return payload
    payload = {"model": model, "messages": messages}
    model_name = model.lower().rsplit("/", 1)[-1]
    if reasoning == "none" and model_name.startswith(("deepseek", "kimi")):
        payload["thinking"] = {"type": "disabled"}
    elif reasoning == "none" and model_name.startswith("qwen"):
        payload["enable_thinking"] = False
    elif reasoning != "auto":
        payload["reasoning_effort"] = reasoning
    return payload


def _read_response_stream(response) -> dict:
    completed_items = []
    for line in response:
        if not line.startswith(b"data:"):
            continue
        event = line[5:].strip()
        if not event or event == b"[DONE]":
            continue
        data = json.loads(event)
        type_ = data.get("type")
        if type_ == "response.output_item.done" and isinstance(data.get("item"), dict):
            completed_items.append(data["item"])
        if type_ in {"response.completed", "response.incomplete", "response.failed"}:
            result = data.get("response") or {}
            result.setdefault("status", type_.split(".", 1)[1])
            if completed_items and not (result.get("output") or result.get("output_text")):
                result["output"] = completed_items
            return result
        if type_ == "error":
            raise ValueError("Responses API 流式请求失败")
    raise _RecoverableError("Responses API 流在译文完成前中断")


def _final_text(data: dict, protocol: str) -> str:
    if not isinstance(data, dict):
        raise ValueError("翻译接口返回格式不正确，请检查接口协议")
    if protocol == "responses":
        status = data.get("status")
        if status == "incomplete":
            reason = (data.get("incomplete_details") or {}).get("reason")
            if reason == "max_output_tokens":
                raise _RecoverableError("模型输出达到长度限制，段落译文不完整", compact=True)
            raise ValueError("Responses API 返回了未完成的译文")
        if status not in (None, "completed") or data.get("error"):
            raise ValueError("Responses API 未完成翻译")
        output = data.get("output") or []
        content = [
            part
            for item in output
            if isinstance(item, dict) and item.get("type") == "message"
            and item.get("role", "assistant") == "assistant"
            and item.get("phase") != "commentary"
            for part in (item["content"] if isinstance(item.get("content"), list) else [])
        ] if output else data.get("output_text")
    else:
        if data.get("choices") == [] and not data.get("error"):
            raise _RecoverableError("模型返回了空的译文列表")
        try:
            choice = data["choices"][0]
            content = choice["message"].get("content")
        except (KeyError, IndexError, TypeError, AttributeError) as exc:
            raise ValueError("Chat Completions 返回格式不正确，请检查翻译接口协议") from exc
        if choice.get("finish_reason") == "length":
            raise _RecoverableError("模型输出达到长度限制，段落译文不完整", compact=True)
        if choice.get("finish_reason") == "content_filter" or choice["message"].get("refusal"):
            raise ValueError("翻译服务拒绝了此段内容")
    if isinstance(content, list):
        if any(isinstance(part, dict) and part.get("type") == "refusal" for part in content):
            raise ValueError("翻译服务拒绝了此段内容")
        content = "".join(part["text"] for part in content if isinstance(part, dict)
                          and part.get("type") in ("text", "output_text") and isinstance(part.get("text"), str))
    if isinstance(content, str):
        content = re.sub(r"^\s*(?:<think>.*?</think>\s*)+", "", content, flags=re.S | re.I).strip()
        if content and not re.match(r"^\s*<think>", content, re.I):
            return content
    # An empty response can affect many batches at once. Wait for the bounded
    # repair pass instead of immediately issuing a request for every block.
    raise _RecoverableError("模型未返回最终译文，可能仍在思考或达到长度限制")


def http_chat(base_url: str, api_key: str, model: str, messages: list[dict], timeout: int = 180, *,
              temperature: float | None = None, connection_attempts: int = 3,
              protocol: str = "auto", reasoning: str = "auto") -> str:
    """Call Chat Completions or Responses using the same transport and retries."""
    url, protocol = _endpoint(base_url, protocol)
    payload = _request_body(protocol, model, messages, reasoning)
    if temperature is not None:
        payload["temperature"] = temperature
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    attempt = 0
    while True:
        req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers=headers, method="POST")
        delay = 0.4 * 2 ** attempt
        try:
            with _open_chat_request(req, timeout=timeout) as response:
                content_type = getattr(response, "headers", {}).get("Content-Type", "")
                if protocol == "responses" and "text/event-stream" in content_type.lower():
                    data = _read_response_stream(response)
                else:
                    data = json.loads(response.read().decode("utf-8"))
            break
        except urllib.error.HTTPError as exc:
            try:
                body = json.loads(exc.read().decode())
                error = body.get("error") or body.get("detail") or body.get("message") or {}
                detail = str(error.get("message", "") if isinstance(error, dict) else error)
                parameter = str(error.get("param", "") if isinstance(error, dict) else "")
            except (ValueError, AttributeError):
                detail, parameter = "", ""
            if api_key:
                detail = detail.replace(api_key, "[redacted]")
            if exc.code in (400, 422) and "temperature" in payload and (
                    parameter == "temperature" or "temperature" in detail.lower()):
                del payload["temperature"]
                continue
            if exc.code in (400, 422):
                lower_detail = detail.lower()
                unsupported = next((key for key in ("reasoning", "reasoning_effort", "thinking", "enable_thinking")
                                    if key in payload and (
                                        parameter == key or parameter.startswith(key + ".")
                                        or key in lower_detail and re.search(r"unsupported|not supported|unknown|invalid", lower_detail)
                                    )), None)
                if unsupported:
                    del payload[unsupported]
                    continue
                if (protocol == "responses" and not payload.get("stream")
                        and "stream" in lower_detail and re.search(r"required|must|only", lower_detail)):
                    payload["stream"] = True
                    continue
            message = f"LLM HTTP {exc.code}: {detail[:400] or exc.reason}"
            if exc.code not in _TEMPORARY_STATUS or re.search(
                    r"insufficient_quota|exceeded your current quota|insufficient balance|余额不足", detail, re.I):
                raise ValueError(message) from exc
            header = (exc.headers or {}).get("Retry-After", "")
            if header.isdigit():
                if int(header) > 30:
                    raise ValueError(message) from exc
                delay = max(delay, int(header))
            if attempt + 1 >= connection_attempts:
                raise _RecoverableError(message, delay=delay) from exc
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise _RecoverableError("翻译服务响应无法解析，可能未完整接收") from exc
        except (urllib.error.URLError, ConnectionError, TimeoutError, ssl.SSLError,
                http.client.IncompleteRead) as exc:
            reason = getattr(exc, "reason", exc)
            message = f"翻译服务连接失败：{reason}。请检查接口地址、网络和代理。"
            if not isinstance(reason, (ConnectionError, TimeoutError, ssl.SSLEOFError, http.client.IncompleteRead)):
                raise ValueError(message) from exc
            if attempt + 1 >= connection_attempts:
                raise _RecoverableError(message, delay=delay) from exc
        time.sleep(delay)
        attempt += 1
    return _final_text(data, protocol)


# ---- 批量翻译(语义单元合并 + 分段批量请求) ----

# 可合并类型:同一页、顺序相邻的段落合并为一个翻译单元(公式/表格/标题打断)
MERGEABLE_TYPES = {"paragraph"}
MAX_UNIT_CHARS = 1200
_SEGMENT_MAX_CHARS = 1800  # 每段(一次请求)累计字符上限
PAPER_TRANSLATION_REVISION = 2
_CONTEXT_TYPES = {"abstract", "paragraph", "list"}
_CONTEXT_CHARS = 450


def _block_text(b: dict) -> str:
    c = b.get("content") or {}
    if isinstance(c, dict):
        return (c.get("text") or "\n".join(c.get("items") or [])).strip()
    return str(c or "").strip()


def build_units(blocks: list[dict]) -> list[dict]:
    """把全量有序块合并为翻译单元。

    规则:
    - 同一页、顺序相邻的 paragraph 块合并(中间出现任何其他块即打断,
      公式/表格/标题天然成为分隔);
    - 其余可翻译类型各自成单元;
    - 单元累计字符超过 MAX_UNIT_CHARS 时截断开新单元。
    返回 [{"first_id", "block_ids", "texts", "page"}]
    """
    units: list[dict] = []
    cur: dict | None = None
    for b in blocks:
        t = b.get("type")
        text = _block_text(b)
        if t not in TRANSLATABLE_TYPES:
            cur = None  # 不可翻译块打断合并
            continue
        if not text:
            continue
        if (
            cur is not None
            and cur.get("mergeable")
            and t in MERGEABLE_TYPES
            and b.get("page") == cur["page"]
            and sum(len(x) for x in cur["texts"]) + len(text) <= MAX_UNIT_CHARS
        ):
            cur["block_ids"].append(b.get("id"))
            cur["texts"].append(text)
            continue
        cur = {
            "first_id": b.get("id"),
            "block_ids": [b.get("id")],
            "texts": [text],
            "page": b.get("page"),
            "mergeable": t in MERGEABLE_TYPES,
        }
        units.append(cur)
    return units


def _unit_marked_text(u: dict) -> str:
    """单元文本;多块单元在块间插入 [[Bx]] 标记,供模型分段返回译文。"""
    texts = u["texts"]
    if len(texts) == 1:
        return texts[0]
    return "".join(f"[[B{i}]]{t}" for i, t in enumerate(texts))


def _writing_guidance(lang_to: str) -> str:
    chinese = lang_to.lower().replace("_", "-").split("-")[0] in {"zh", "cmn", "yue", "chinese"}
    style = ("用自然的中文学术语言。按中文习惯调整主语、修饰语和从句的位置，必要时拆分长句。"
             if chinese else "使用符合目标语言习惯的学术表达，必要时调整句序或拆分长句。")
    return (style + "保留论证关系、否定、推测、范围、数字、引文和术语。上下文仅用于理解指代和统一术语，"
            "只翻译标出的目标文本，保留段落边界及标记。")


def _section_context(blocks: list[dict]) -> tuple[dict, list[str], list[str]]:
    positions, headings, prose = {}, [], []
    heading = ""
    for block in blocks:
        kind = block.get("type")
        if kind == "heading":
            heading = _block_text(block) or heading
        positions[block.get("id")] = len(headings)
        headings.append(heading)
        prose.append(_block_text(block) if kind in _CONTEXT_TYPES else "")
    return positions, headings, prose


def _reference_context(positions, headings, prose, target_ids, paper_title: str) -> str:
    indices = [positions[bid] for bid in target_ids]
    first, last = min(indices), max(indices)
    heading = headings[first]
    lines = []
    if paper_title:
        lines.append(f"论文标题：{paper_title[:300]}")
    if heading:
        lines.append(f"当前章节：{heading[:300]}")
    # Stop at section boundaries, but allow a figure, equation or page break
    # between the target and its neighboring prose.
    for label, indices, truncate in (
        ("前文", range(first - 1, -1, -1), lambda text: text[-_CONTEXT_CHARS:]),
        ("后文", range(last + 1, len(prose)), lambda text: text[:_CONTEXT_CHARS]),
    ):
        for index in indices:
            if headings[index] != heading:
                break
            if prose[index]:
                lines.append(f"{label}：{truncate(prose[index])}")
                break
    return "\n".join(lines)


def build_batch_prompt(units: list[dict], abstract: str, lang_to: str, *, context: str = "") -> str:
    """一次请求翻译多条:编号列表 + 共享 Abstract 术语锚点。"""
    lines: list[str] = []
    if abstract:
        lines.append(f"【论文背景】{abstract[:800]}")
    if context:
        lines.append(f"【参考上下文，仅供理解】\n{context}")
    lines.append(_writing_guidance(lang_to))
    lines.append(f"下面有 {len(units)} 条待翻译文本,每条以 [ID:n] 开头:")
    for i, u in enumerate(units):
        lines.append(f"[ID:{i}] {u['_body']}")
    lines.append(
        f"请把每条翻译成{lang_to}。只输出译文,一行一条,保持 [ID:n] 前缀,格式:\n"
        "[ID:0] 译文0\n[ID:1] 译文1\n"
        "含 [[Bx]] 标记的多段文本按段翻译:译文之间同样用 [[Bx]] 分隔,"
        "顺序与段数保持一致;\n"
        "不要输出任何其他内容;公式与专有名词保留原文;"
        "术语与【论文背景】保持一致;保留 [[EQn]] 占位符原样不动。"
    )
    return "\n".join(lines)


_NUMBERED_TOKEN = re.compile(
    r"[\[［【]\s*[\[［【]\s*(EQ|B)\s*([0-9０-９]{1,6})\s*[\]］】]\s*[\]］】]"
    r"|[\[［【]\s*ID\s*[:：]\s*([0-9０-９]{1,6})\s*[\]］】]", re.I)
_EQ_TOKEN = re.compile(r"\[\[EQ\d+\]\]")


def _normalize_tokens(text: str) -> str:
    # Only normalize numbered protocol tokens. Never normalize the actual
    # mathematics, bibliography or punctuation in the translated prose.
    return _NUMBERED_TOKEN.sub(lambda m: f"[ID:{int(m[3])}]" if m[3] else
                               f"[[{m[1].upper()}{int(m[2])}]]", text)


def _valid_piece(text: str, source: str) -> bool:
    return (bool(text.strip()) and not re.search(r"\[\[B\d+\]\]|\[ID:\d+\]", text)
            and sorted(_EQ_TOKEN.findall(text)) == sorted(_EQ_TOKEN.findall(source)))


def parse_batch_output(text: str, n: int) -> dict[int, str]:
    """解析模型返回的 [ID:n] 译文列表(按前缀切分,容忍行内换行)。

    模型回显 prompt 中的示例行(如 "[ID:0] 译文0")会产生重复编号:
    保留首次出现的译文,后续重复编号忽略。
    """
    out: dict[int, str] = {}
    text = _normalize_tokens(text or "")
    matches = list(re.finditer(r"\[ID:(\d+)\]\s*", text))
    for i, m in enumerate(matches):
        idx = int(m.group(1))
        if 0 <= idx < n and idx not in out:
            end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
            out[idx] = text[m.end():end].strip()
    return out


_BLOCK_MARK_RE = re.compile(r"\[\[B(\d+)\]\]")


def split_unit_output(text: str, n_blocks: int) -> dict[int, str]:
    """把多段单元译文按 [[Bx]] 标记中的编号切分回各块。

    - 无标记:整段归块 0(模型忽略标记的兜底);
    - 首个标记之前的前导文字丢弃(模型可能加说明);
    - 段数不足时缺失的块不产出。
    """
    if n_blocks <= 1 or not text:
        return {0: (text or "").strip()}
    matches = list(_BLOCK_MARK_RE.finditer(text))
    if not matches:
        return {0: text.strip()}
    out: dict[int, str] = {}
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        seg = text[m.end():end].strip()
        idx = int(m.group(1))
        if seg and 0 <= idx < n_blocks and idx not in out:
            out[idx] = seg
    return out


def translate_batch(
    doc_dir: Path,
    block_ids: list[str],
    settings: dict[str, Any],
    cache: TranslateCache,
    http_post: Callable[..., str] = http_chat,
    *, exact: bool = False, reuse_legacy_cache: bool = False,
) -> dict[str, Any]:
    """翻译指定块:先合并为语义单元,再分段批量请求 LLM。

    返回 {"results": {block_id: {"text", "cached", "unit", "blocks"} | {"error", "unit", "blocks"}},
          "total_units": N}
    - 合并单元的译文按 [[Bx]] 切分,逐块挂回对应 block_id(unit 指向单元首块);
    - http_post 可注入用于测试。
    """
    doc_file = Path(doc_dir) / "document.json"
    if not doc_file.is_file():
        return {"results": {bid: {"error": "文档数据不存在", "blocks": [bid]} for bid in block_ids}, "total_units": 0}
    data = json.loads(doc_file.read_text(encoding="utf-8"))
    blocks = data.get("blocks", [])
    doc_meta = data.get("document", {})
    pdf_hash = doc_meta.get("id") or Path(doc_dir).name

    model = settings.get("llm_model") or ""
    lang_to = settings.get("lang_to") or "zh"
    base_url = settings.get("llm_base_url") or ""
    api_key = settings.get("llm_api_key") or ""
    options = translation_options(settings)
    profile = translation_profile(settings)
    temperature = profile.pop("temperature", None)
    custom_prompt = translation_prompt(settings)
    concurrency = max(1, min(16, int(settings.get("llm_concurrency") or 3)))

    abstract = ""
    for b in blocks:
        if b.get("type") == "abstract":
            abstract = _block_text(b)
            if abstract:
                break
    paper_title = doc_meta.get("title") or next(
        (_block_text(b) for b in blocks if b.get("type") == "document_title" and _block_text(b)), "")
    positions, headings, prose = _section_context(blocks)

    wanted = set(block_ids)
    candidates = [b for b in blocks if b.get("id") in wanted] if exact else blocks
    units = [u for u in build_units(candidates) if any(bid in wanted for bid in u["block_ids"])]
    covered = {bid for u in units for bid in u["block_ids"]}

    results: dict[str, dict[str, Any]] = {}
    # 请求了但不在任何单元(不存在/不可翻译)
    for bid in wanted - covered:
        results[bid] = {"error": "块不存在或不可翻译", "blocks": [bid]}

    segments: list[list[dict]] = []
    cur: list[dict] = []
    cur_chars = 0
    section = ""
    for u in units:
        text = _unit_marked_text(u)
        heading = headings[positions[u["first_id"]]]
        if cur and (section != heading or cur_chars + len(text) > _SEGMENT_MAX_CHARS):
            segments.append(cur)
            cur, cur_chars = [], 0
        cur.append(u)
        cur_chars += len(text)
        section = heading
        u["_text"] = text
    if cur:
        segments.append(cur)

    def prepare(u, context_profile):
        text = u["_text"]
        key = cache_key(pdf_hash, text, model, lang_to, base_url, temperature=temperature, profile=context_profile)
        hit = cache.get(key)
        if hit is None and reuse_legacy_cache:
            hit = cache.get(cache_key(pdf_hash, text, model, lang_to, base_url, temperature=temperature, profile=profile))
        first = u["first_id"]
        if hit is not None and (isinstance(hit, str) and len(u["block_ids"]) == 1 and hit.strip()
                                or isinstance(hit, list) and len(hit) == len(u["block_ids"])
                                and all(isinstance(p, str) and p.strip() for p in hit)):
            parts = hit if isinstance(hit, list) else [hit]
            for j, bid in enumerate(u["block_ids"]):
                part = parts[j] if j < len(parts) else ""
                if part:
                    results[bid] = {"text": part, "cached": True, "unit": first, "blocks": [bid]}
                else:
                    results[bid] = {"error": "缺少该段译文(缓存)", "unit": first, "blocks": [bid]}
            return False
        u["_key"] = key
        u["_body"], u["_ph"] = _placeholderize(text)
        u["_individual_keys"] = [
            cache_key(pdf_hash, source, model, lang_to, base_url, temperature=temperature, profile=context_profile)
            for source in u["texts"]
        ]
        return True

    work_items = []
    for segment in segments:
        ids = [bid for u in segment for bid in u["block_ids"]]
        context = _reference_context(positions, headings, prose, ids, paper_title)
        identity = json.dumps([abstract[:800], context, [u["_text"] for u in segment]], ensure_ascii=False)
        context_profile = {**profile, "paper_translation": PAPER_TRANSLATION_REVISION,
                           "context_sha256": hashlib.sha256(identity.encode("utf-8")).hexdigest()}
        uncached = [u for u in segment if prepare(u, context_profile)]
        if uncached:
            work_items.append((uncached, context))

    fatal = threading.Event()
    fatal_reason = []
    def call(messages, *, recovery=False):
        if fatal.is_set():
            raise ValueError(fatal_reason[0])
        try:
            # An extra repair round is one request, not another full set of transport retries.
            params = {**options, "connection_attempts": 1} if recovery and http_post is http_chat else options
            return http_post(base_url, api_key, model, translation_messages(messages, custom_prompt), **params)
        except ValueError as exc:
            if re.search(r"LLM HTTP (401|403|404)\b", str(exc)):
                fatal_reason.append(str(exc))
                fatal.set()
            elif re.search(r"LLM HTTP 413|context[_ ]length|context window|maximum context|too many tokens",
                           str(exc), re.I):
                raise _RecoverableError(str(exc), compact=True) from exc
            raise

    def excerpt(bid, source, *, recovery=False, compact=False):
        body, equations = _placeholderize(source)
        reference = _reference_context(positions, headings, prose, [bid], paper_title)
        instructions = (f"Translate this excerpt into {lang_to}. Return only its translation. "
                        f"Keep [[EQn]] placeholders exactly.\n{_writing_guidance(lang_to)}")
        if not compact:
            instructions += f"\n【论文背景】{abstract[:800]}\n【参考上下文】\n{reference}"
        if recovery:
            instructions += "\n仅输出当前单段译文，不要附加编号、说明或其他段落。"
            if equations:
                instructions += "\n以下标记各保留一次，不要展开为公式或添加定界符：" + " ".join(equations)
        answer = call([{"role": "system", "content": instructions},
                       {"role": "user", "content": body}], recovery=recovery)
        answer = re.sub(r"^\[ID:0\]\s*", "", _normalize_tokens(answer.strip()))
        if not _valid_piece(answer, body):
            raise _RecoverableError("模型返回的段落标记或公式占位符与原文不符")
        return _restore_placeholders(answer, equations)

    def persist(u, partial):
        values = [partial[bid].get("text") for bid in u["block_ids"]]
        if all(values):
            cache.put(u["_key"], values if len(values) > 1 else values[0])
        else:
            for key, value in zip(u["_individual_keys"], values):
                if value:
                    cache.put(key, value)

    def failure(exc, bid, retry):
        if isinstance(exc, _RecoverableError):
            retry[bid] = exc
        elif isinstance(exc, (ConnectionError, TimeoutError, http.client.IncompleteRead, json.JSONDecodeError)):
            retry[bid] = _RecoverableError(str(exc), delay=1)
        return {"error": str(exc)}

    def work(item):
        seg, context = item
        batch_units = []
        partial, retry = {}, {}
        for u in seg:
            for j, key in enumerate(u["_individual_keys"]):
                hit = cache.get(key)
                if isinstance(hit, str) and hit.strip():
                    partial[u["block_ids"][j]] = {"text":hit, "cached":True}
            if not any(bid in partial for bid in u["block_ids"]):
                batch_units.append(u)
        parsed, batch_error = {}, None
        if batch_units:
            try:
                raw = call([{"role":"user", "content":build_batch_prompt(batch_units, abstract, lang_to, context=context)}])
                parsed = parse_batch_output(raw, len(batch_units))
            except (OSError, ValueError, RuntimeError) as exc:
                batch_error = exc
        for index, u in enumerate(batch_units):
            value = parsed.get(index, "")
            if not value:
                continue
            multi = len(u["texts"]) > 1
            if multi and not _BLOCK_MARK_RE.search(value):
                continue
            pieces = split_unit_output(value, len(u["texts"]))
            inputs = split_unit_output(u["_body"], len(u["texts"]))
            for j, output in pieces.items():
                if _valid_piece(output, inputs[j]):
                    partial[u["block_ids"][j]] = {"text":_restore_placeholders(output, u["_ph"]), "cached":False}
        for u in seg:
            for j, bid in enumerate(u["block_ids"]):
                if bid not in partial:
                    if batch_error and not (isinstance(batch_error, _RecoverableError) and batch_error.compact):
                        partial[bid] = failure(batch_error, bid, retry)
                        continue
                    try:
                        text = excerpt(bid, u["texts"][j], compact=batch_error is not None)
                        partial[bid] = {"text": text, "cached": False}
                    except (OSError, ValueError, RuntimeError) as exc:
                        partial[bid] = failure(exc, bid, retry)
            persist(u, partial)
            for bid in u["block_ids"]:
                partial[bid].update(unit=u["first_id"], blocks=[bid])
        return partial, retry

    pending = {}
    with ThreadPoolExecutor(max_workers=max(1, min(concurrency, len(work_items) or 1))) as pool:
        for part, retry in pool.map(work, work_items):
            results.update(part)
            pending.update(retry)

    # Let the parallel work and any rate limit burst finish first. Only retry
    # isolated gaps, in document order. Keep the original unit/cache identity.
    repairs = {bid: (u, text) for u in units for bid, text in zip(u["block_ids"], u["texts"])
               if bid in pending}
    for round_index, delay in enumerate((1, 3)):
        if not pending or fatal.is_set() or reuse_legacy_cache:
            break
        time.sleep(max(delay, max(exc.delay for exc in pending.values())))
        consecutive_errors = 0
        for bid in list(pending)[:12]:
            if fatal.is_set():
                break
            u, source = repairs[bid]
            previous = pending.pop(bid)
            try:
                text = excerpt(bid, source, recovery=True, compact=previous.compact or round_index > 0)
            except (OSError, ValueError, RuntimeError) as exc:
                results[bid].update(failure(exc, bid, pending))
                consecutive_errors += 1
                if consecutive_errors >= 3 or getattr(exc, "delay", 0):
                    break
            else:
                results[bid] = {"text": text, "cached": False, "unit": u["first_id"], "blocks": [bid]}
                persist(u, results)
                consecutive_errors = 0
    return {"results": results, "total_units": len(units)}
