"""Conservative abbreviations grounded in a paper's own explicit definitions."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import re

_SHORT = re.compile(r"[(（]([A-Z]{2,9})s?[)）]")
_WORDS = re.compile(r"[A-Za-z]+")
_USES = re.compile(r"(?<![A-Za-z0-9_])([A-Z]{2,9})s?(?![A-Za-z0-9_])")
_STOP = {"of", "for", "the", "and", "a", "an", "in", "on", "by", "to", "with", "from", "de", "la", "des"}
_TYPES = {"paragraph", "abstract", "caption", "document_title", "heading"}


@dataclass(frozen=True)
class Definition:
    short: str
    phrase: str
    block_id: str


def _phrase(before, short):
    """Use the contiguous, shortest prior phrase with exactly these initials."""
    words = list(_WORDS.finditer(before))
    cursor, index = len(before), len(short) - 1
    for word in reversed(words[-15:]):
        if not re.fullmatch(r"[\s‐‑–-]*", before[word.end():cursor]):
            break
        value = word[0]
        cursor = word.start()
        if value.lower() in _STOP and index != len(short) - 1 and value[0].upper() != short[index]:
            continue
        if (len(value) < 2 or value.isupper() or value[0].upper() != short[index]
                or (index in {0, len(short)-1} and value.lower() in _STOP)):
            break
        if not index:
            if cursor == 0 and len(before) == 150:
                break  # the left edge of a truncated word is not evidence
            if cursor and before[cursor-1] in "_/$\\":
                break
            found = " ".join(before[cursor:].split())
            if len(found) <= 120 and len(found) > len(short) * 2:
                return found
            break
        index -= 1
    return ""


def collect(rows) -> dict[str, Definition]:
    """Input is a stream of (block_id, type, text). Conflicts are not resolved by guessing."""
    seen = {}
    ambiguous = set()
    for block_id, kind, text in rows:
        if kind not in _TYPES or not text or not block_id:
            continue
        for match in _SHORT.finditer(text):
            short = match[1]
            phrase = _phrase(text[max(0, match.start()-150):match.start()], short)
            if not phrase or short in ambiguous:
                continue
            prior = seen.get(short)
            if prior and prior.phrase.casefold() != phrase.casefold():
                ambiguous.add(short)
                del seen[short]
            elif not prior and len(seen) < 200:
                seen[short] = Definition(short, phrase, block_id)
    return seen


def by_block(blocks):
    items = collect((b.id, b.type.value, b.content.text) for b in blocks)
    result = defaultdict(list)
    for entry in items.values():
        result[entry.block_id].append([entry.short, entry.phrase])
    return result


def context(items, sources):
    if not items:
        return ""
    pairs = []
    seen = set()
    for source in sources:
        for match in _USES.finditer(source):
            short = match[1]
            if short not in items or short in seen:
                continue
            seen.add(short)
            phrase = items[short].phrase
            if phrase.casefold() not in source.casefold():
                pairs.append(f"{short} = {phrase}")
                if len(pairs) >= 6:
                    break
        if len(pairs) >= 6:
            break
    if not pairs:
        return ""
    return "论文中定义的缩写，仅用于消歧，勿自行展开或改写：" + "；".join(pairs)
