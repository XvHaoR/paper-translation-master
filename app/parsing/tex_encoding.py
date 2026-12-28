"""Handle a specific bad ToUnicode mapping in mixed CJK/TeX papers.

Some generators assign TeX-Uniff-0 (byte + FF00) to Latin Computer Modern
as well as to the CJK fonts. In that font, 1 becomes Q in fullwidth form
and lowercase English looks like halfwidth kana. Never transliterate CJK
characters. Let MuPDF read the original embedded Type 1 glyph names, only
on the disposable in-memory analysis document, before loading text.
"""
from __future__ import annotations

import re

_LATIN = re.compile(r"(?:[A-Z]{6}\+)?CM(?:R|BX|SS|TI|SL|TT|B|SSI|SSBX)\d+")
_BAD_RANGE = re.compile(rb"\b1\s+beginbfrange\s*<00>\s*<ff>\s*<ff00>\s*endbfrange\b", re.I)


def _bad_map(stream):
    if not stream or len(stream) > 4096:
        return False
    return (b"/TeX-Uniff-0" in stream and _BAD_RANGE.search(stream) is not None
            and stream.count(b"beginbfrange") == 1 and b"beginbfchar" not in stream
            and b"usecmap" not in stream)


def repair_tex_mapping(document, pages):
    """Return the number of defective Latin font maps ignored by this reader."""
    seen, fixed = set(), 0
    for number in pages:
        try:
            fonts = document.get_page_fonts(number-1)
        except (AttributeError, ValueError, RuntimeError, IndexError):
            continue
        for ref, _, kind, name, *_ in fonts:
            if kind != "Type1" or not ref or ref in seen or not _LATIN.fullmatch(name or ""):
                continue
            seen.add(ref)
            try:
                # Do not touch a font with a custom encoding, an external
                # substitution, or a mapping that contains other ranges.
                if (document.xref_get_key(ref,"Encoding")[0] != "null"
                        or document.xref_get_key(ref,"FontDescriptor/FontFile")[0] != "xref"):
                    continue
                tag,value = document.xref_get_key(ref,"ToUnicode")
                if tag != "xref":
                    continue
                cmap = int(value.split()[0])
                _,size = document.xref_get_key(cmap,"Length")
                if not 0 < int(size) <= 8192 or not _bad_map(document.xref_stream(cmap)):
                    continue
                # The CMap object can be shared with genuine CJK fonts.
                # Remove only this reference; never rewrite the stream.
                document.xref_set_key(ref,"ToUnicode","null")
                fixed += 1
            except (AttributeError, TypeError, IndexError, ValueError, RuntimeError, OSError):
                continue
    return fixed
