"""Safe translation chunks and checks, independent of provider and UI.

The unit of storage remains the OCR block. Only the request is split; never
rewrite a PDF region, infer a missing number or try to translate a TeX token.
"""
from __future__ import annotations

import re
import unicodedata
from collections import Counter
from bisect import bisect_right


# Use the exact same grammar for shielding *input* literals and recognizing
# returned markers, including fullwidth punctuation and OCR-added spaces.
NUMBERED_TOKEN = re.compile(
    r"[\[［【]\s*[\[［【]\s*(EQ|B)\s*([0-9０-９]{1,6})\s*[\]］】]\s*[\]］】]"
    r"|[\[［【]\s*ID\s*[:：]\s*([0-9０-９]{1,6})\s*[\]］】]", re.I)

_PROTECTED = re.compile(
    r"(?<!\\)\$\$.*?(?<!\\)\$\$|\\\(.*?\\\)|\\\[.*?\\\]"
    r"|(?<!\\)\$(?!\$)(?:\\.|[^$\\\n])+?\$(?![$\d])"
    r"|(?:\x60{3}|~~~).*?(?:\x60{3}|~~~)|\x60[^\x60\n]+\x60"
    r"|!?\[[^\]\n]*\]\([^\s)]+\)|https?://[^\s<>，。；！？、（）]+|(?<!\w)10\.\d{4,9}/[^\s<>，。；！？、（）]+"
    r"|(?<![\w.+-])[\w.+-]+@[\w.-]+\.\w+"
    r"|" + NUMBERED_TOKEN.pattern, re.S | re.I)
_PLACEHOLDER = re.compile(r"\[\[EQ\d+\]\]")


def protect(text: str, offset: int = 0) -> tuple[str, dict[str, str]]:
    slots: dict[str, str] = {}

    def replace(match: re.Match) -> str:
        key = f"[[EQ{offset + len(slots)}]]"
        slots[key] = match[0]
        return key
    return _PROTECTED.sub(replace, text), slots


def restore(text: str, slots: dict[str, str]) -> str:
    # A substitution must not be fed back into a later replacement.
    return _PLACEHOLDER.sub(lambda match: slots.get(match[0], match[0]), text)


def _mask(text: str) -> str:
    return _PROTECTED.sub(lambda match: "\0" * len(match[0]), text)


def copied_english(source: str, answer: str, language: str) -> bool:
    """A verbatim long English passage is not a Chinese translation.

    Keep this stricter than the non-blocking length/number review. References,
    author lists, tables and algorithms are excluded by the caller.
    """
    if language.lower().replace("_", "-").split("-")[0] not in {"zh", "cmn", "yue", "chinese"}:
        return False
    if re.search(r"[\u3400-\u9fff]", source + answer):
        return False
    original = re.findall(r"[a-zA-Z]{2,}", _PLACEHOLDER.sub(" ", source).lower())
    if len(original) < 16 or not {"the", "of", "for", "we", "a", "is", "are", "to", "was"} & set(original):
        return False
    return original == re.findall(r"[a-zA-Z]{2,}", _PLACEHOLDER.sub(" ", answer).lower())


_ABBREV = re.compile(r"(?:\b(?:figs?|eqs?|refs?|no|vol|dr|prof|vs|approx|cf|et\s+al|e\.g|i\.e)|\b[A-Z])\.$", re.I)
_BOUNDARY = re.compile(r"[\n\r]+|[。！？!?；;]+[\"'”’」】)]*|[.][\"'”’)]*(?=\s|$)|\s+|[，、,](?!\d)")
_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")


def split_source(text: str, limit: int) -> list[str]:
    """Lossless, sentence-first partition. An indivisible atom may exceed limit.

    The original whitespace stays in the pieces so that a stitched result can
    retain list breaks and a retry gets exactly the same cache key.
    """
    if limit < 1:
        raise ValueError("Invalid translation span")
    if len(text) <= limit:
        return [text]
    masked = _mask(text)
    ends, clauses, spaces = [], [], []
    for m in _BOUNDARY.finditer(masked):
        pos = m.end()
        lead = m[0][0]
        if lead == "." and _ABBREV.search(masked[max(0, pos-14):pos]):
            continue
        if lead in "\r\n.!?。！？":
            ends.append(pos)
        elif lead.isspace():
            spaces.append(pos)
        else:
            clauses.append(pos)
    # Whitespace immediately following a sentence is attached to the left.
    all_points = sorted(set(ends + clauses + spaces))
    result, start = [], 0
    while len(text) - start > limit:
        stop = start + limit
        boundary = None
        for points in (ends, clauses, spaces):
            i = bisect_right(points, stop)
            if i and points[i-1] > start + limit // 3:
                boundary = points[i-1]
                break
        if boundary is None:
            i = bisect_right(all_points, stop)
            if i and all_points[i-1] > start:
                boundary = all_points[i-1]
            elif _CJK.match(masked[stop]) and _CJK.match(masked[stop-1]):
                boundary = stop
            elif i < len(all_points):
                boundary = all_points[i]
            else:
                break
        while boundary < len(text) and text[boundary].isspace():
            boundary += 1
        if text[start:boundary].strip():
            result.append(text[start:boundary])
        elif result:
            result[-1] += text[start:boundary]
        else:
            # Preserve leading whitespace without creating a request for it.
            if boundary == len(text):
                return [text]
            return [text[:boundary] + part if i == 0 else part
                    for i, part in enumerate(split_source(text[boundary:], limit))]
        start = boundary
    if start < len(text):
        result.append(text[start:])
    return result or [text]


def stitch(parts: list[str], translations: list[str], lang: str) -> str:
    if not parts or len(parts) != len(translations) or any(not value.strip() for value in translations):
        raise ValueError("译文分段不完整")
    east_asian = lang.lower().split("-")[0].split("_")[0] in {"ja", "zh", "cmn", "yue"}
    result = [translations[0].strip()]
    for index, text in enumerate(translations[1:]):
        trailing = parts[index][len(parts[index].rstrip()):]
        if "\n" in trailing:
            separator = "\n" * trailing.count("\n")
        elif east_asian and (re.search(r"[。！？；，：、”）]$", result[-1])
                            or _CJK.match(text.strip()) or _CJK.search(result[-1][-1:])):
            separator = ""
        else:
            separator = " "
        result.extend((separator, text.strip()))
    return "".join(result)


_NUMBER = re.compile(r"(?<![A-Za-z\d])(?P<sign>[-+−]?)(?P<mantissa>(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)"
                     r"(?P<exponent>[Ee][+\-−]?\d+)?(?P<percent>\s*[%‰])?(?![\dA-Za-z])")
_CITATION = re.compile(r"\[\s*\d+(?:\s*[,;–−-]\s*\d+)*\s*\]")
_POWERS = {"thousand": 3, "million": 6, "billion": 9, "trillion": 12,
           "千": 3, "万": 4, "萬": 4, "百万": 6, "百萬": 6, "亿": 8, "億": 8,
           "万亿": 12, "萬億": 12, "M": 6, "K": 3}
_SCALED = re.compile(
    r"(?<![A-Za-z\d.])(?<!\d,)(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?"
    r"(?:\s*((?i:thousand|million|billion|trillion)(?![a-zA-Z])|万亿|萬億|百万|百萬|万|萬|亿|億|千(?![米克瓦帕升秒]))"
    r"|([MK])(?=\s*(?:(?i:instances|examples|samples|records|rows|users|parameters|tokens|observations|"
    r"(?:(?:web )?search )?queries|documents|features|images|entries)\b|"
    r"[个個条條行筆笔份名]|样本|樣本|实例|實例)))")


def _scaled(match):
    # Compare 1.7 billion with 17 亿 using exact decimal digits. Avoid treating
    # M (molar) and K (kelvin) as multipliers outside count-noun contexts.
    digits, fraction, unit, short = match.groups()
    places = _POWERS[unit.lower() if unit else short]
    fraction = (fraction or "")[1:]
    head = digits.replace(",", "") + fraction[:places].ljust(places, "0")
    tail = fraction[places:].rstrip("0")
    return (head.lstrip("0") or "0") + ("." + tail if tail else "") + " "


def _quantities(text: str) -> Counter[str]:
    # Keep the warning conservative. Single digits often become words in
    # translation. Don't compare every reference, chemical subscript or ID.
    # A Chinese comma separates clauses, even between two adjacent numbers.
    plain = unicodedata.normalize("NFKC", _CITATION.sub(" ", _mask(text)).replace("，", ", "))
    plain = _SCALED.sub(_scaled, plain)
    plain = re.sub(r"(?<=\d)(?=(?:x|bits?|bytes?|[kMGTP]B|ms|ppm|mm|cm|km|kg|mg|mL|Hz|kHz|MHz|GHz)(?![A-Za-z]))",
                   " ", plain)
    plain = re.sub(r"(?<=\d)\s*[-–—−]\s*(?=\d)", " ", plain)
    counts = Counter()
    for match in _NUMBER.finditer(plain):
        number = match["mantissa"].replace(",", "")
        if len(number) == 1 and not match["percent"] and not match["exponent"]:
            continue
        # Match implicit positive values, Unicode minus and regional percent spacing.
        sign = "-" if match["sign"] in {"−", "-"} else ""
        exponent = (match["exponent"] or "").lower().replace("−", "-")
        counts[sign + number + exponent + (match["percent"] or "").strip()] += 1
    return counts


def review_translation(source: str, target: str, language: str) -> list[str]:
    """Non-blocking hints for human review. Never mutate or reject a translation."""
    if not source.strip() or not target.strip():
        return []
    notes = []
    if any(char.isdigit() for char in source + target):
        for_counts = target
        if re.search(r"\btop[-\s]*10\b", source, re.I):
            for_counts = re.sub(r"前十(?![一二三四五六七八九十百千万萬])", "前10", target)
        before, after = _quantities(source), _quantities(for_counts)
        if before != after:
            brief = []
            for label, delta in (("原文", before-after), ("译文", after-before)):
                if delta:
                    brief.append(label + " " + "、".join(list(delta)[:4]))
            notes.append("数字写法或数量有差异，请核对" + "（" + "，".join(brief) + "）")
    chinese = language.lower().replace("_", "-").split("-")[0] in {"zh", "cmn", "yue"}
    if chinese and len(re.findall(r"[A-Za-z]{3,}", _mask(source))) >= 14:
        if not re.search(r"[\u3400-\u9fff]", _mask(target)):
            notes.append("较长的外语段落中未检测到中文译文，请核对")
        elif len(_mask(target).replace("\0", "").strip()) * 9 < len(_mask(source).replace("\0", "").strip()):
            notes.append("译文明显短于原文，请核对是否漏译")
    return notes
