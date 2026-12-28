"""Shared, bounded paper context for the existing translation worker pool."""
from __future__ import annotations

import hashlib
import json
import re
import threading

from app.services import paper_context, translation_review

# Shared across concurrent requests (including the web reader's partial batches).
_LOCKS = [threading.Lock() for _ in range(64)]
_BIBLIOGRAPHY = re.compile(r"(?:^|\s)(references|bibliography|literature cited|参考文献)\s*[.:：]?$", re.I)
_CONTROL = re.compile(r"\[\[?(?:ID:|EQ|B)\d+\]\]?|https?://\S+|\S+@\S+", re.I)
_REVIEW_LIMIT = 6400


def profile(settings: dict) -> str:
    return "context-v1" if settings.get("llm_context_enabled", True) is True else "basic-v1"


def _clean(text: str) -> str:
    return " ".join(_CONTROL.sub(" ", text).split())


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def _relevant(terms: dict, text: str) -> dict:
    found = {}
    remaining = 320
    for term, target in terms.items():
        size = len(term) + len(target) + 2
        if size > remaining:
            continue
        if re.search(r"(?<![a-zA-Z0-9_])" + re.escape(term) + r"(?![a-zA-Z0-9_])",
                     text, 0 if term.isupper() else re.I):
            found[term] = target
            remaining -= size
    return found


class PaperSession:
    """Derive neighbors before filtering by selection or cache, using original order."""

    def __init__(self, blocks, title, units, settings, key_for, cache, auxiliary):
        self.lang = settings.get("lang_to") or "zh"
        self.profile = profile(settings)
        self.enhanced = self.profile == "context-v1"
        self.cache = cache
        self.auxiliary = auxiliary
        self.fallback = False
        self.summary = ""
        self.terms = {}
        self.suspects = {}
        self.corrected = 0
        ctx = paper_context.build_context(blocks, title)
        self.abstract = _clean(ctx["abstract"])
        self.title = _clean(ctx["title"])[:120]
        types = {b.get("id"): b.get("type") for b in blocks}
        # Include source edits and unit boundaries, even for repeated short phrases.
        source = _digest([title, [[b.get("id"), b.get("type"), b.get("page")] for b in blocks],
                          [[u["block_ids"], u["texts"]] for u in units]])
        self.key = key_for(self.profile + ":" + source)
        self.lock = _LOCKS[int(self.key[:4], 16) % len(_LOCKS)]
        previous = ""
        for index, unit in enumerate(units):
            bid = unit["first_id"]
            section = _clean(ctx["sections"].get(bid, ""))
            unit["_index"] = index
            unit["_section"] = section
            unit["_skip"] = types[bid] in ("authors", "reference") or bool(_BIBLIOGRAPHY.search(section))
            unit["_prose"] = not unit["_skip"] and types[bid] in ("abstract", "paragraph", "list")
            unit["_before"] = previous
            if unit["_prose"]:
                previous = _clean(unit["texts"][-1])[-145:]
        following = ""
        for unit in reversed(units):
            unit["_after"] = following
            if unit["_prose"]:
                following = _clean(unit["texts"][0])[:145]
        if self.enhanced:
            self._prepare(ctx)
        self.namespace = self.key + ":" + _digest([self.summary, self.terms])

    def _prepare(self, ctx):
        # Cache a failed optional pass too: a reader requesting 16 blocks at a time
        # must not repeatedly pay the timeout or use inconsistent glossaries.
        key = "analysis:" + self.key
        with self.lock:
            analysis = self.cache.get(key)
            if not isinstance(analysis, dict):
                try:
                    raw = self.auxiliary(paper_context.analysis_prompt(ctx, self.lang))
                    analysis = paper_context.parse_analysis(raw, ctx)
                except Exception:
                    analysis = {}
                self.cache.put(key, analysis)
        self.summary = analysis.get("summary", "")
        self.terms = analysis.get("terms", {})
        self.fallback = not (self.summary or self.terms)

    def reset_failed_analysis(self):
        key = "analysis:" + self.key
        with self.lock:
            if self.cache.get(key) == {}:
                self.cache.put(key, None)

    def context(self, segment):
        if not self.enhanced:
            return self.abstract[:800]
        active = [u for u in segment if not u["_skip"]]
        if not active:
            return ""
        sections = list(dict.fromkeys(u["_section"] for u in active if u["_section"]))
        terms = _relevant(self.terms, "\n".join(u["_body"] for u in active))
        background = [
            ("标题", self.title[:90]),
            ("全文概述", self.summary),
            ("摘要原文", self.abstract[:160 if self.summary else 520]),
            ("当前章节", " / ".join(sections)[:120]),
            ("统一术语", "；".join(f"{k}→{v}" for k, v in terms.items())),
            ("前段末尾", active[0]["_before"]),
            ("后段开头", active[-1]["_after"]),
        ]
        return "\n".join(f"{k}：{v}" for k, v in background if v)

    def inspect(self, unit):
        if not self.enhanced or unit["_skip"]:
            return
        for j, bid in enumerate(unit["block_ids"]):
            source = unit["_sources"][j]
            translated = unit["_parts"][j]
            terms = _relevant(self.terms, source)
            try:
                flags = translation_review.issues(source, translated, terms, self.lang)
            except (ArithmeticError, ValueError, RecursionError):
                flags = ["自动核对未完成"]
            if flags:
                self.suspects[bid] = {"id": bid, "source": source, "translated": translated,
                                      "issues": flags, "terms": terms}

    def review(self, fresh):
        """At most one bounded correction pass per paper. Never send clean blocks."""
        urgent = {"数值或百分比不符", "引文编号不符", "疑似漏译", "疑似未译"}
        candidates = [item for bid, item in self.suspects.items() if bid in fresh]
        if not candidates:
            return {}
        marker = "review:" + self.namespace
        selected = []
        for item in sorted(candidates, key=lambda i: not urgent.intersection(i["issues"])):
            if len(item["source"]) + len(item["translated"]) > _REVIEW_LIMIT:
                continue
            if len(translation_review.review_prompt(selected + [item], self.lang)) <= _REVIEW_LIMIT:
                selected.append(item)
            if len(selected) == 4:
                break
        if not selected:
            return {}
        with self.lock:
            if self.cache.get(marker):
                return {}
            self.cache.put(marker, True)
        try:
            raw = self.auxiliary(translation_review.review_prompt(selected, self.lang))
            corrections = translation_review.accepted_corrections(raw, selected, self.lang)
        except Exception:
            return {}
        for bid in corrections:
            del self.suspects[bid]
        self.corrected = len(corrections)
        return corrections

    def metadata(self):
        return {"translation_profile": self.profile, "context_fallback": self.fallback,
                "context_review_count": len(self.suspects), "context_corrected_count": self.corrected}
