"""Keep each figure asset unique and retain composite figures from the source PDF.

PaddleOCR's `large` policy keeps detected outer boxes; it cannot invent a
missing outer box. When a single numbered caption follows consecutive panel
blocks, retain their original PDF rectangle, including subplot labels/legends.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
import re
import fitz

from app.models.ir import Block, BlockType
from app.services.figure_recovery import crop_figure, numbered_figure, recover_composite_figures, uses_caption_recovery

_IMAGE_BOX = re.compile(r"_box_(\d+(?:\.\d+)?)_(\d+(?:\.\d+)?)_(\d+(?:\.\d+)?)_(\d+(?:\.\d+)?)\.")
_RASTER = {".png", ".jpg", ".jpeg", ".webp", ".gif"}


def _asset(root: Path, relative: str) -> Path | None:
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()) or not path.is_file() or path.suffix.lower() not in _RASTER:
        return None
    return path


def _figure_asset(block: Block, sizes: dict, root: Path) -> list[Path]:
    relative = block.content.image_path or ""
    if not relative.strip() or "\x00" in relative:
        return []
    directory = (root / relative).resolve()
    if not directory.is_relative_to(root.resolve()) or directory == root.resolve():
        return []
    if not directory.is_dir():
        path = _asset(root, relative)
        return [path] if path else []
    candidates = [p for p in sorted(directory.iterdir()) if _asset(root, p.relative_to(root.resolve()).as_posix())]
    # Legacy official IR pointed every panel at the same page imgs directory.
    # Resolve its own bbox instead of repeating every image for every panel.
    size = sizes.get(block.page)
    if len(block.bbox) == 4 and size and all(size):
        expected = [block.bbox[i] * size[i % 2] for i in range(4)]
        matches = []
        for candidate in candidates:
            match = _IMAGE_BOX.search(candidate.name)
            if match:
                distance = sum(abs(float(value) - target) for value, target in zip(match.groups(), expected))
                matches.append((distance, candidate))
        if matches:
            matches.sort(key=lambda value: value[0])
            distance, path = matches[0]
            if distance <= 12 and (len(matches) == 1 or matches[1][0] > distance + 1):
                return [path]
            return []
    # Ambiguous directories must not leak neighbouring panels into this block.
    return candidates if len(candidates) == 1 else []


def _save_image(block: Block, output: Path, content: bytes, suffix=".png") -> Block:
    name = hashlib.sha256(content).hexdigest()[:24] + suffix
    relative = f"assets/media/{name}"
    destination = output / relative
    destination.parent.mkdir(parents=True, exist_ok=True)
    if not destination.is_file():
        destination.write_bytes(content)
    image = block.model_copy(deep=True)
    image.content.image_path = relative
    return image


def _missing_figure(block: Block, document, size, output: Path) -> Block:
    # Don't guess from another attachment or trust mismatched pixel coordinates.
    if (document is not None and 1 <= block.page <= len(document) and size
            and all(size) and len(block.bbox) == 4):
        try:
            page = document[block.page - 1]
            if abs(size[0] / size[1] * page.rect.height / page.rect.width - 1) <= .03:
                content, _ = crop_figure(page, fitz.Rect(block.bbox))
                image = _save_image(block, output, content)
                image.content.note = "图片资源缺失，已按原 PDF 位置恢复"
                return image
        except (ValueError, RuntimeError, ZeroDivisionError, OverflowError):
            pass
    image = block.model_copy(deep=True)
    image.content.image_path = None
    image.content.text = image.content.text or f"图片未能恢复，请核对原 PDF 第 {block.page} 页"
    image.quality.needs_review = True
    image.quality.warnings.append("图片资源不可读或位置无法确认，已保留原图定位")
    return image


def export_figures(blocks: list[Block], data: dict, root: Path, output: Path) -> list[Block]:
    blocks = sorted(blocks, key=lambda b: (b.page, b.order))
    sizes = {p["number"]: (p["width"], p["height"]) for p in data.get("pages", [])}
    groups, removed = {}, set()
    document = None
    pdf = root / "original.pdf"
    def open_document():
        nonlocal document
        if document is None and pdf.is_file():
            try:
                document = fitz.open(pdf)
            except (RuntimeError, ValueError, OSError):
                return None
        return document
    use_geometry = uses_caption_recovery(data)
    if use_geometry:
        groups, removed = recover_composite_figures(blocks, sizes, pdf, output)
    try:
        for index, caption in enumerate([] if use_geometry else blocks):
            if caption.type is not BlockType.CAPTION or not numbered_figure(caption) or len(caption.bbox) != 4:
                continue
            members = []
            for previous in reversed(blocks[:index]):
                if previous.page != caption.page:
                    break
                if previous.type not in (BlockType.FIGURE, BlockType.CAPTION, BlockType.EQUATION_INLINE):
                    break
                if (numbered_figure(previous) or previous.anchor_kind == "table"
                        or previous.layout_label in {"table_title", "table_caption"}):
                    break
                if len(previous.bbox) == 4:
                    members.append(previous)
            panels = [b for b in members if b.type is BlockType.FIGURE and b.bbox]
            if len(panels) < 2 or not pdf.is_file():
                continue
            # A caption above the pictures or intervening body text is not
            # evidence that these are panels of one figure.
            if any(b.bbox[3] > caption.bbox[1] + .02 for b in panels):
                continue
            if open_document() is None or not 1 <= caption.page <= len(document):
                continue
            page = document[caption.page - 1]
            left = min([caption.bbox[0]] + [b.bbox[0] for b in members])
            right = max([caption.bbox[2]] + [b.bbox[2] for b in members])
            top = min(b.bbox[1] for b in members)
            bottom = max(b.bbox[3] for b in members)
            # Include plot labels and legends omitted by region detection,
            # stopping before the numbered caption (kept as searchable text).
            bottom = max(bottom, caption.bbox[1] - .008)
            box = fitz.Rect(max(0, left - .005), max(0, top - .005),
                            min(1, right + .005), min(caption.bbox[1] - .003, bottom + .003))
            try:
                content, bbox = crop_figure(page, box, max_scale=2.5)
            except (ValueError, RuntimeError, OverflowError):
                continue
            first = min(panels, key=lambda b: b.order)
            combined = _save_image(first, output, content)
            combined.bbox = bbox
            combined.source.regions = [{"page": first.page, "bbox": bbox}]
            groups[first.id] = combined
            groups[caption.id] = caption.model_copy(update={
                "anchor_id": first.id, "anchor_kind": "figure", "placement": "after",
            })
            removed.update(b.id for b in members if b.id != first.id)
        result = []
        for block in blocks:
            if block.id in removed:
                continue
            if block.id in groups:
                result.append(groups[block.id])
            elif (block.type in (BlockType.ALGORITHM, BlockType.CODE) or block.layout_label == "formula_list"
                  or block.type is BlockType.TABLE and block.content.html and len(block.source.regions) <= 1):
                # Keep selectable OCR as the primary representation. The
                # facsimile is independent evidence for equations and indents.
                preview = block.model_copy(deep=True)
                preview.content.image_path = None
                try:
                    path = _asset(root, block.content.image_path) if block.content.image_path else None
                    if path:
                        preview = _save_image(block, output, path.read_bytes(), path.suffix.lower())
                    elif len(block.bbox) == 4 and open_document() is not None and 1 <= block.page <= len(document):
                        page = document[block.page - 1]
                        size = sizes.get(block.page)
                        if size and all(size) and abs(size[0] / size[1] * page.rect.height / page.rect.width - 1) < .03:
                            box = (fitz.Rect(block.bbox) + (-.003, -.003, .003, .003)) & fitz.Rect(0, 0, 1, 1)
                            content, _ = crop_figure(page, box, max_scale=2.25 if block.type is BlockType.TABLE else 3.)
                            preview = _save_image(block, output, content)
                except (RuntimeError, OSError, ValueError, OverflowError, ZeroDivisionError):
                    pass
                if preview.type in (BlockType.ALGORITHM, BlockType.CODE) and not (preview.content.text or "").strip():
                    preview.quality.needs_review = True
                    preview.quality.warnings.append("未返回可复制的代码，请核对 PDF 原图。")
                result.append(preview)
            elif block.type is BlockType.FIGURE:
                try:
                    paths = _figure_asset(block, sizes, root)
                    content = paths[0].read_bytes() if paths else None
                except (OSError, ValueError):
                    content = None
                # Deduplicate files by content, never the PDF anchors themselves.
                if content:
                    result.append(_save_image(block, output, content, paths[0].suffix.lower()))
                else:
                    result.append(_missing_figure(block, open_document(), sizes.get(block.page), output))
            else:
                result.append(block)
        return result
    finally:
        if document is not None:
            document.close()
