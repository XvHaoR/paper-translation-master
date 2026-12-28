"""Section-scoped requests with bounded, per-paragraph recovery."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from collections import Counter
import re
import threading
import time

from app.services.llm_transport import TransportError

# Treat full-width punctuation, whitespace and digits as protocol variants only
# inside a numbered marker. Normalizing the whole reply can alter mathematics.
_MARKER = re.compile(
    r"[\[［【]\s*[\[［【]\s*([EＥ][QＱ]|[BＢ])\s*([0-9０-９]{1,6})\s*[\]］】]\s*[\]］】]"
    r"|[\[［【]\s*[IＩ][DＤ]\s*[:：]\s*([0-9０-９]{1,6})\s*[\]］】]", re.I)
_EQ = re.compile(r"\[\[EQ\d+\]\]")
_PART = re.compile(r"\[\[B(\d{1,6})\]\]")
_UNEXPECTED = re.compile(r"[\[［【]\s*(?:ID\s*[:：]|[\[［【]\s*(?:EQ|B)\s*\d)", re.I)


def normalize_markers(text):
    return _MARKER.sub(lambda m: f"[ID:{int(m[3])}]" if m[3] else
                       f"[[{'B' if len(m[1]) == 1 else 'EQ'}{int(m[2])}]]", text)


def valid_piece(text, source):
    return (isinstance(text, str) and bool(text.strip())
            and not _UNEXPECTED.search(_EQ.sub("", text))
            and sorted(_EQ.findall(text)) == sorted(_EQ.findall(source)))


def _accept(unit, value):
    """Keep unambiguous fragments even when another ID or B marker is missing."""
    count = len(unit["texts"])
    if count == 1:
        pieces = {0: value}
    else:
        marks = list(_PART.finditer(value))
        ids = [int(m[1]) for m in marks]
        occurrences = Counter(ids)
        pieces = {}
        for i, m in enumerate(marks):
            j = ids[i]
            if j >= count or occurrences[j] != 1:
                continue
            end = marks[i + 1].start() if i + 1 < len(marks) else len(value)
            pieces[j] = value[m.end():end].strip()
    for j, part in pieces.items():
        if valid_piece(part, unit["_sources"][j]):
            unit["_parts"][j] = part


def _segments(units, limit):
    group, size = [], 0
    for unit in units:
        if any(unit["_parts"]):
            continue  # Partial hits will request only the remaining paragraphs.
        text = unit["_body"]
        # Long CJK passages have a higher token density than English papers.
        cost = len(text) + len(re.findall(r"[\u3040-\u9fff\uac00-\ud7af]", text))
        if group and (size + cost > limit or len(group) >= 16 or
                      group[-1]["_index"] + 1 != unit["_index"] or
                      group[-1]["_section_id"] != unit["_section_id"]):
            yield group
            group, size = [], 0
        group.append(unit)
        size += cost
    if group:
        yield group


def run_batches(units, limit, concurrency, batch, single, save):
    """Initial calls are parallel. Persist successes before repairing isolated gaps."""
    stopped = threading.Event()
    partial = [(u, j) for u in units if any(u["_parts"])
               for j, value in enumerate(u["_parts"]) if not value]

    def request(group):
        for attempt in range(3):
            if stopped.is_set():
                return group, "接口配置错误，未继续请求", False
            try:
                output = batch(group)
            except (TransportError, OSError, ValueError, RuntimeError) as exc:
                if getattr(exc, "status", None) in (401, 403, 404):
                    stopped.set()
                if getattr(exc, "compact", False):
                    return group, str(exc), True
                # A transport failure has no usable fragments. Retry the
                # request as a whole instead of fanning out into many calls.
                if attempt == 2 or not getattr(exc, "retryable", isinstance(exc, OSError)):
                    return group, str(exc), False
                time.sleep(max(2 ** attempt, getattr(exc, "delay", 0)))
                continue
            for i, u in enumerate(group):
                _accept(u, output.get(i, ""))
            return group, "", False

    def repair(job):
        u, j, compact = job
        if stopped.is_set():
            return None, "接口配置错误，未继续请求", False, 0
        try:
            text = normalize_markers(single(u, j, compact).strip())
            text = re.sub(r"^\[ID:0\]\s*", "", text).strip()
            if valid_piece(text, u["_sources"][j]):
                return text, "", False, 0
            return None, "单段译文为空或标记不完整", True, 0
        except (TransportError, OSError, ValueError, RuntimeError) as exc:
            if getattr(exc, "status", None) in (401, 403, 404):
                stopped.set()
            return None, str(exc), getattr(exc, "retryable", isinstance(exc, OSError)), getattr(exc, "delay", 0)

    groups = list(_segments(units, limit))
    gaps = []
    if groups:
        with ThreadPoolExecutor(max_workers=min(concurrency, len(groups))) as pool:
            for group, error, compact in pool.map(request, groups):
                save(group)
                for u in group:
                    for j, part in enumerate(u["_parts"]):
                        if not part:
                            u["_errors"][j] = error or "分段或公式标记不完整"
                            if not error or compact:
                                gaps.append((u, j, compact))

    # A provider that ignores all formatting must not turn a long paper into
    # hundreds of extra calls. Previously cached gaps are primary requests.
    jobs = [(u, j, False) for u, j in partial] + gaps[:12]
    for attempt in range(2):
        if not jobs or stopped.is_set():
            break
        retry, wait = [], 0
        changed = {}
        with ThreadPoolExecutor(max_workers=min(concurrency, len(jobs), 3)) as pool:
            for (u, j, _), (text, error, retryable, delay) in zip(jobs, pool.map(repair, jobs)):
                if text:
                    u["_parts"][j] = text
                    changed[u["_key"]] = u
                else:
                    u["_errors"][j] = error
                    if retryable:
                        retry.append((u, j, True))
                        wait = max(wait, delay)
        save(changed.values())
        jobs = retry[:12]
        if jobs and attempt == 0 and wait and not stopped.is_set():
            time.sleep(wait)
