"""Recover figures split into multiple outputs by the VL 1.8 layout model."""
from __future__ import annotations

from collections import defaultdict
import hashlib
import logging
from pathlib import Path
import re

import fitz

from app.models.ir import Block, BlockType

logger = logging.getLogger(__name__)
_NUMBERED_FIGURE = re.compile(
    r"^\s*(?:(?:Extended Data\s+)?Fig(?:ure)?\.?\s*\d+(?:\s*[.|:：]|\s*$)|图\s*\d+\b)",
    re.I,
)
_CAPTION_LABELS = {"figure_title", "figure_caption"}
_PAGE_FURNITURE = {BlockType.PAGE_HEADER, BlockType.PAGE_FOOTER, BlockType.PAGE_NUMBER}


def uses_caption_recovery(data: dict) -> bool:
    parser = data.get("document", {}).get("parser", {})
    return (
        parser.get("name") in {"paddleocr-vl-official", "paddleocr-vl-cloud"}
        and parser.get("version") == "PaddleOCR-VL-1.8"
    )


def _numbered_caption(block: Block) -> bool:
    return (
        block.type in {BlockType.CAPTION, BlockType.FOOTNOTE}
        and bool(_NUMBERED_FIGURE.match(block.content.text or ""))
    )


def _continuation(blocks: list[Block], left: Block) -> list[Block]:
    return [
        block for block in blocks if block.id != left.id and not _numbered_caption(block)
        and block.layout_label in _CAPTION_LABELS | {"vision_footnote", "footnote"}
        and len(block.bbox) == 4 and (block.content.text or "").strip()
        and (len(block.content.text.strip()) >= 24 or block.bbox[3] - block.bbox[1] >= .035)
        and 0 <= block.bbox[0] - left.bbox[2] <= .06
        and abs(block.bbox[1] - left.bbox[1]) <= .012
    ]


def _horizontal_overlap(first: fitz.Rect, second: fitz.Rect) -> float:
    return min(first.x1, second.x1) - max(first.x0, second.x0)


def _nearest_panels(candidates: list[Block], caption_top: float) -> list[Block]:
    """Start at the last panel and stop at a substantial gap between rows."""
    panels = []
    top = caption_top
    for block in sorted(candidates, key=lambda block: block.bbox[3], reverse=True):
        if top - block.bbox[3] > (.06 if panels else .045):
            break
        top = min(top, block.bbox[1])
        panels.append(block)
    return panels


def _group(blocks: list[Block], captions: tuple[Block, ...], other_captions: list[Block]):
    caption_band = fitz.Rect(captions[0].bbox)
    for caption in captions[1:]:
        caption_band |= fitz.Rect(caption.bbox)
    caption_top = min(block.bbox[1] for block in captions)
    positioned = [(block, fitz.Rect(block.bbox)) for block in blocks if len(block.bbox) == 4]

    floor = 0.0
    for other in other_captions:
        box = fitz.Rect(other.bbox)
        if _horizontal_overlap(box, caption_band) <= .012:
            continue
        if box.y0 - .012 <= caption_top <= box.y1:
            return None
        if box.y1 < caption_top:
            floor = max(floor, box.y1)

    panels = _nearest_panels([
        block for block, box in positioned if block.type is BlockType.FIGURE
        and floor <= box.y0 and box.y1 <= caption_top + .002
        and caption_band.x0 - .027 <= box.x0 < box.x1 <= caption_band.x1 + .027
    ], caption_top)
    if len(panels) < 2:
        return None
    boxes = [fitz.Rect(block.bbox) for block in panels]
    chart_top = min(box.y0 for box in boxes)
    members = {block.id for block in panels}
    caption_ids = {block.id for block in captions}
    figure_boxes = list(boxes)
    for block, box in positioned:
        if (block.id in members or block.id in caption_ids
                or box.y0 >= caption_top or box.y1 <= floor):
            continue
        if _horizontal_overlap(box, caption_band) < .002:
            continue

        figure_label = (
            (block.layout_label in _CAPTION_LABELS and not _numbered_caption(block)
             and box.y0 >= chart_top - .023)
            or (block.layout_label == "vision_footnote" and box.y0 >= chart_top)
        )
        if (figure_label and box.y1 < caption_top
                and caption_band.x0 - .027 <= box.x0 <= box.x1 <= caption_band.x1 + .027):
            figure_boxes.append(box)
            members.add(block.id)
        elif block.type is BlockType.PARAGRAPH and len(block.content.text or "") <= 180 and any(
            box in panel for panel in boxes
        ):
            members.add(block.id)
        elif box.y1 <= chart_top and block.type is not BlockType.FIGURE:
            # A preceding body block sets the top limit; it is outside the figure.
            floor = max(floor, box.y1)
        elif block.type not in _PAGE_FURNITURE:
            return None

    clip = fitz.Rect(
        max(0., min(caption_band.x0, *(box.x0 for box in figure_boxes)) - .006),
        max(floor, min(box.y0 for box in figure_boxes) - .008),
        min(1., max(caption_band.x1, *(box.x1 for box in figure_boxes)) + .006),
        max(max(box.y1 for box in figure_boxes), caption_top - .003),
    )
    if clip.is_empty or clip.y1 > caption_top + .002 or not all(box in clip for box in figure_boxes):
        return None
    return min(panels, key=lambda block: block.order), members, clip


def _crop(page: fitz.Page, normalized: fitz.Rect) -> tuple[bytes, list[float]]:
    to_page = fitz.Matrix(page.rect.width, page.rect.height)
    clip = normalized * to_page
    if normalized.y0 < .08:
        for kind, coordinates in page.get_bboxlog():
            rule = fitz.Rect(coordinates)
            if (kind in {"fill-path", "stroke-path"} and rule.width > .85 * page.rect.width
                    and rule.y1 < .08 * page.rect.height and rule.height <= 1.5
                    and clip.y0 <= rule.y1 <= clip.y0 + 4):
                clip.y0 = rule.y1 + .75
    pixmap = page.get_pixmap(clip=clip, dpi=288, alpha=False, annots=False)
    return pixmap.tobytes("png"), list(clip * ~to_page)


def recover_composite_figures(
    blocks: list[Block], sizes: dict, pdf: Path, output: Path,
) -> tuple[dict[str, Block], set[str]]:
    replacements: dict[str, Block] = {}
    removed: set[str] = set()
    if not pdf.is_file():
        return replacements, removed
    pages = defaultdict(list)
    for block in blocks:
        pages[block.page].append(block)
    try:
        with fitz.open(pdf) as document:
            for number, page_blocks in pages.items():
                size = sizes.get(number)
                if not size or not all(size) or not 1 <= number <= len(document):
                    continue
                page = document[number - 1]
                if page.rotation or abs(size[0] / size[1] / (page.rect.width / page.rect.height) - 1) > .03:
                    continue
                anchors = [block for block in page_blocks if _numbered_caption(block) and len(block.bbox) == 4]
                caption_groups = [(anchor, *_continuation(page_blocks, anchor)) for anchor in anchors]
                claimed = set()
                for captions in caption_groups:
                    if len(captions) > 2:
                        continue
                    other_captions = [
                        block for group in caption_groups if group[0].id != captions[0].id for block in group
                    ]
                    group = _group(page_blocks, captions, other_captions)
                    if group is None:
                        continue
                    first, members, clip = group
                    ids = members | {caption.id for caption in captions}
                    if claimed & ids:
                        continue
                    content, bbox = _crop(page, clip)
                    name = hashlib.sha256(content).hexdigest()[:24] + ".png"
                    relative = f"assets/media/{name}"
                    target = output / relative
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(content)
                    combined = first.model_copy(deep=True)
                    combined.layout_label = "image"
                    combined.content.image_path = relative
                    combined.bbox = bbox
                    combined.source.regions = [{"page": number, "bbox": bbox}]
                    replacements[first.id] = combined
                    for caption in captions:
                        replacements[caption.id] = caption.model_copy(update={
                            "type": BlockType.CAPTION, "layout_label": "figure_caption",
                            "anchor_id": first.id, "anchor_kind": "figure", "placement": "after",
                        })
                    claimed.update(ids)
                    removed.update(members - {first.id})
    except (OSError, ValueError, RuntimeError):
        logger.warning("恢复 PDF 组图失败，保留其余原始图块", exc_info=True)
    return replacements, removed
