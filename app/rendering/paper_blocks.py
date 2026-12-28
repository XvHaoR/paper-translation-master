"""Semantic HTML rendering. Tables never round-trip through a Markdown grid."""
import html
import re

from app.models.ir import BlockType
from app.parsing.equation_labels import LABEL
from app.rendering.html_renderer import render_table_text_nodes, _official_math_node
from app.rendering.markdown_exporter import render_markdown
from app.rendering.markdown_util import clean_latex, clean_table_html, split_inline_latex, strip_math_delimiters


_SHORT_SCRIPT = re.compile(r"(?<![\w./\\])([A-Za-z])_([A-Za-z0-9]{1,2})(?!\w|\.\w|[/\\])")


def _program_text(part, mathematical):
    if not mathematical:
        return html.escape(part)
    # Restrict inferred subscripts to short variables in math pseudocode.
    # Preserve the literal underscores in the copy payload, not in TeX.
    return _SHORT_SCRIPT.sub(r"\1<sub>\2</sub>", html.escape(part))


def original_evidence(block, label, expanded=False):
    path = block.content.image_path or ""
    if not re.fullmatch(r"assets/(?:crops|media)/[A-Za-z0-9_-]{1,160}\.(?:png|jpe?g|webp)", path, re.I):
        return ""
    attr = " open" if expanded else ""
    asset = html.escape(path, quote=True)
    return (f'<details class="pl-program-original"{attr}><summary>核对原图</summary>'
            f'<a data-paper-zoom="true" aria-label="打开完整图片" href="{asset}" target="_blank" rel="noopener">'
            f'<img loading="lazy" alt="{label}" src="{asset}"></a></details>')


def _program(block):
    """Keep markup and indentation literal except for mathematical notation."""
    text = (block.content.text or "").replace("\r\n", "\n").replace("\r", "\n")
    algorithm = block.type is BlockType.ALGORITHM
    label = "伪代码" if algorithm else "代码"
    mathematical = algorithm and ("←" in text or r"\leftarrow" in text) and "$" in text
    lines = []
    for line in text.split("\n"):
        parts = split_inline_latex(line) if algorithm else [("text", line)]
        fragment = "".join(_official_math_node(strip_math_delimiters(part), display=False)
                           if kind == "latex" else _program_text(part, mathematical) for kind, part in parts)
        lines.append(f'<span class="pl-program-line">{fragment}</span>')
    parts = [f'<div class="pl-program" dir="ltr" translate="no" data-code-source="{html.escape(text, quote=True)}">',
             f'<div class="pl-program-head"><strong>{label}</strong></div>']
    parts.append(original_evidence(block, label, not text.strip() or block.quality.needs_review))
    if text.strip():
        parts.append('<div class="pl-program-body">' + "\n".join(lines) + '</div>')
    return "".join(parts) + "</div>"


def retype_fragment(fragment, block, *, first_abstract):
    """Change a legacy text wrapper while preserving its inline HTML and TeX."""
    fragment = re.sub(r'^\s*<h2>Abstract</h2>', '', fragment, flags=re.I)
    fragment = re.sub(r'^\s*<h[1-6]>(.*?)</h[1-6]>\s*$', r'<p>\1</p>', fragment, flags=re.S)
    if block.type in {BlockType.HEADING, BlockType.DOCUMENT_TITLE}:
        level = 1 if block.type is BlockType.DOCUMENT_TITLE else (block.heading_level or 2)
        body = re.sub(r'^\s*<p>(.*?)</p>\s*$', r'\1', fragment, flags=re.S)
        return f'<h{level}>{body}</h{level}>'
    if block.type is BlockType.ABSTRACT and first_abstract:
        fragment = '<h2>Abstract</h2>' + fragment
    return fragment


def block_html(block, render, *, first_abstract=True):
    if block.type in (BlockType.ALGORITHM, BlockType.CODE):
        return _program(block)
    if block.type is BlockType.LIST and block.layout_label == "formula_list":
        return render(render_markdown([block])) + original_evidence(block, "公式")
    if block.type is BlockType.LIST and block.layout_label == "affiliation_list":
        return render(render_markdown([block])) + original_evidence(block, "作者单位")
    if block.type is BlockType.PARAGRAPH and block.layout_label == "algorithm_steps":
        from app.parsing.pseudocode import prose_steps
        heading, steps = prose_steps(block.content.text or "")
        if steps and all(s for _, s in steps):
            title = f'<strong class="pl-step-title">{html.escape(heading)}</strong>' if heading else ""
            items = "".join(f'<div class="pl-step"><span>{n})</span><div>{render(s)}</div></div>'
                            for n, s in steps)
            return f'<div class="pl-step-sequence">{title}{items}</div>'
    if block.type is BlockType.TABLE and block.content.html:
        return render_table_text_nodes(clean_table_html(block.content.html))
    if block.type is BlockType.ABSTRACT:
        body = re.sub(r"^\s*(?:#{1,6}\s*)?Abstract\b[.：:\s]*", "", block.content.text or "", flags=re.I)
        return ("<h2>Abstract</h2>" if first_abstract else "") + render(body)
    if block.type in (BlockType.EQUATION_BLOCK,BlockType.EQUATION_INLINE):
        latex = clean_latex(strip_math_delimiters(block.content.latex or ""))
        display = block.type is BlockType.EQUATION_BLOCK
        if not latex and block.content.image_path:
            return render(render_markdown([block]))
        content = _official_math_node(latex,display=display)
        number = (block.content.note or "").strip().strip("()")
        if display and LABEL.fullmatch(number) and r"\tag" not in latex:
            content = f'<div class="paper-equation">{content}<span class="paper-equation-number">({html.escape(number)})</span></div>'
        return content
    return render(render_markdown([block]))
