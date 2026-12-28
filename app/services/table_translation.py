"""Translate only text slots. Layout, data and math never come from the model."""
from __future__ import annotations

import html
from html.parser import HTMLParser
import re

from app.rendering.markdown_util import clean_table_html, markdown_table_to_html

TABLE_REVISION = 2
MAX_LABELS_PER_REQUEST = 24

# Keep quantities, identifiers, formulae and common unit symbols in the template.
# Split before translation so even a faulty response cannot move data between rows.
_LETTER = r"[^\W\d_⁰¹²³⁴⁵⁶⁷⁸⁹₀-₉]"
_FIXED = re.compile(
    r"\$\$.*?\$\$|\$[^$\n]+\$|\\\(.*?\\\)|\\\[.*?\\\]|\\n"
    r"|https?://[^\s]+|(?<![\w.+-])[\w.+-]+@[\w.-]+\.\w+"
    r"|\[\[(?:EQ|B)\d+\]\]|\[ID:\d+\]"
    # Keep dotted names, camel-case method identifiers, evaluation cut-offs
    # and hyperparameters intact, e.g. r.fit, TreeNet, AUC@10, depth=0.5.
    r"|(?<!\w)(?:[A-Za-z_]\w*\.)+[A-Za-z_]\w*"
    r"|(?<!\w)[A-Za-z][\w.-]*@\d+(?!\w)"
    r"|(?<!\w)[A-Za-z_]\w*\s*=\s*[+−-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+−-]?\d+)?"
    r"|(?<!\w)(?:[A-Za-z]+[a-z][A-Z][A-Za-z]*|[A-Z]{2,}[a-z]+[A-Za-z]*|[a-z][A-Z]{2,})(?!\w)"
    r"|(?<!\w)[A-Za-z][A-Za-z_.-]*[\d₀-₉][\w.-]*"
    r"|[⁺⁻⁰¹²³⁴⁵⁶⁷⁸⁹₊₋₀-₉]+"
    r"|[<>≤≥≈=±+−-]?\d+(?:[.,]\d+)*(?:[eE][+−-]?\d+)?[%‰]?"
    rf"|(?<!{_LETTER})(?:[fpnuµμmcdhkMG]?(?:mol|m|s|g|L|l|Pa|Hz|J|W|V|A|N|K|B|ha|cal)|"
    rf"min|sec|msec|ms|hr|yr|yrs|wk|ppm|ppb|ppt|rpm|kWh|mmHg|pH|°[CF]|[A-Z]{{2,3}})(?!{_LETTER})"
    r"|(?<!\w)(?:day|year|month|week|hour)s?(?=[⁻−^-]\d|⁻[¹²³])"
    r"|[()（）\[\]【】]"
    rf"|(?<!{_LETTER})(?!a\s+[a-z])[A-Za-zα-ωΑ-Ω](?!{_LETTER})",
    re.S,
)
_WORDS = re.compile(rf"{_LETTER}(?:.*{_LETTER})?", re.S)


def valid_label(text: str) -> bool:
    # Fixed tokens have already been separated. Do not allow a completion to
    # introduce new quantities, markup, Markdown grids or math delimiters.
    return bool(_WORDS.search(text)) and not re.search(r"[\d⁰¹²³⁴⁵⁶⁷⁸⁹₀-₉<>$|\\\r\n±=≤≥≈%‰]", text)


def table_html(content: dict) -> str:
    if content.get("html"):
        return content["html"]
    text = content.get("text") or ""
    return markdown_table_to_html(text) or (text if re.match(r"\s*<table\b", text, re.I) else "")


class TablePlan(HTMLParser):
    """A sanitized table template with integer slots shared by repeated labels."""

    def __init__(self, content: dict):
        super().__init__(convert_charrefs=True)
        self.parts: list[str | int] = []
        self.labels: dict[str, int] = {}
        self._cell = self._fixed = 0
        value = table_html(content)
        if value:
            self.feed(clean_table_html(value))
            self.close()

    def handle_starttag(self, tag, attrs):
        self.parts.append(self.get_starttag_text())
        if tag in ("th", "td", "caption"):
            self._cell += 1
        if tag in ("sub", "sup", "code"):
            self._fixed += 1

    def handle_endtag(self, tag):
        self.parts.append(f"</{tag}>")
        if tag in ("th", "td", "caption"):
            self._cell -= 1
        if tag in ("sub", "sup", "code"):
            self._fixed -= 1

    def handle_data(self, data):
        if not self._cell or self._fixed:
            self.parts.append(html.escape(data, quote=False))
            return
        start = 0
        for match in _FIXED.finditer(data):
            self._label(data[start:match.start()])
            self.parts.append(html.escape(match[0], quote=False))
            start = match.end()
        self._label(data[start:])

    def _label(self, value):
        match = _WORDS.search(value)
        if not match:
            self.parts.append(html.escape(value, quote=False))
            return
        label = " ".join(match[0].split())
        if label.upper() in {"RMSE", "MAPE", "AIC", "BIC", "ANOVA", "MANOVA", "ANCOVA", "CI", "STD", "N/A"}:
            self.parts.append(html.escape(value, quote=False))
            return
        self.parts.extend((html.escape(value[:match.start()], quote=False),
                           self.labels.setdefault(label, len(self.labels)),
                           html.escape(value[match.end():], quote=False)))

    def render(self, translations: dict[str, str]) -> str:
        values = []
        for label in self.labels:
            translated = translations.get(label)
            if not isinstance(translated, str) or not valid_label(translated):
                raise ValueError("表格译文不完整或含有额外数据，请重试")
            values.append(html.escape(translated, quote=False))
        return "".join(values[part] if isinstance(part, int) else part for part in self.parts)


def needs_translation(block: dict) -> bool:
    return block.get("type") == "table" and bool(TablePlan(block.get("content") or {}).labels)


def apply_translation(block, value):
    """Rebuild against the displayed OCR (including PDF-verified column fixes)."""
    from app.models.ir import BlockType
    from app.rendering.markdown_exporter import html_table_to_markdown

    if block.type is BlockType.TABLE:
        if not isinstance(value, dict):
            raise ValueError("表格译文格式无效")
        block.content.html = TablePlan(block.content.model_dump()).render(value)
        block.content.text = html_table_to_markdown(block.content.html)
    else:
        block.content.text = value
        if block.type is BlockType.LIST:
            block.content.items = value.splitlines()
