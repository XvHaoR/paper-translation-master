"""Distinguish empty model output from a blank PDF page.

Native, local PaddleOCR gets one bounded retry on a flattened page. For
cloud jobs never re-upload a document. Keep evidence for human review.
"""
from __future__ import annotations

import hashlib
import logging
from pathlib import Path
import tempfile

import pymupdf as pm

from app.models.ir import Block, BlockContent, BlockType, QualityInfo, SourceInfo, SourceMethod
from app.parsing.page_strategy import map_label_to_block_type

logger = logging.getLogger(__name__)


def has_body(raw):
    for b in raw.get("res", raw).get("parsing_res_list") or ():
        label = str(b.get("block_label", b.get("label", "")))
        kind = map_label_to_block_type(label)
        if kind in {"unknown", "page_header", "page_footer", "page_number"}:
            continue
        if kind == "figure" and (b.get("block_bbox") or b.get("bbox")):
            return True
        if str(b.get("block_content", b.get("content", "")) or "").strip():
            return True
    return False


def _has_ink(page):
    rect = page.rect
    scale = min(1., 680 / max(rect.width, rect.height, 1.))
    # Ignore isolated running heads and folios on otherwise empty pages.
    clip = pm.Rect(.03*rect.width, .07*rect.height, .97*rect.width, .93*rect.height)
    pix = page.get_pixmap(matrix=pm.Matrix(scale, scale), colorspace=pm.csGRAY,
                          clip=clip, alpha=False, annots=False)
    return sum(v < 207 for v in pix.samples) >= 28


def _render(page):
    scale = min(2.5, 2400 / max(page.rect.width, page.rect.height, 1.))
    return page.get_pixmap(matrix=pm.Matrix(scale, scale), alpha=False, annots=False)


def retry_local_pages(pages, pdf_path, store, retry):
    """Run only after the prediction iterator has closed. Never nest two GPU streams."""
    empty = [p for p in pages if not has_body(p.raw)]
    if not empty:
        return
    attempts = 0
    with pm.open(pdf_path) as pdf:
        for record in empty:
            if attempts >= 3:
                break
            try:
                page = pdf[record.page - 1]
                if not _has_ink(page):
                    continue
                attempts += 1
                with tempfile.TemporaryDirectory(dir=store.output.parent, prefix=".ocr-recheck-") as folder:
                    raster = Path(folder) / "retry.pdf"
                    with pm.open() as one:
                        sheet = one.new_page(width=page.rect.width, height=page.rect.height)
                        sheet.insert_image(sheet.rect, pixmap=_render(page))
                        one.save(raster, deflate=True)
                    temp = Path(folder) / "page"
                    raw, md = retry(raster, temp, record.page)
                    if not has_body(raw):
                        continue
                    record.output_dir = store.store(record.page, temp)
                    record.raw, record.markdown = raw, md
                    logger.info("Recovered empty OCR result from flattened page %s", record.page)
            except (OSError, RuntimeError, ValueError, TypeError, IndexError):
                # An optional retry cannot invalidate other completed pages.
                logger.warning("Failed to recheck OCR page %s", record.page, exc_info=True)


def retain_missing_pages(ir, raw_pages, root):
    """Keep a visible anchor and a review warning for a page missed by OCR."""
    empty = [p.number for p in ir.pages if not has_body(raw_pages[f"page_{p.number:03d}"])]
    if not empty or len(empty) == len(ir.pages):
        return  # a completely empty recognition is a job error, not a success
    with pm.open(root / "original.pdf") as pdf:
        for number in empty:
            if not 1 <= number <= len(pdf):
                continue
            page = pdf[number-1]
            try:
                if not _has_ink(page):
                    continue
                data = _render(page).tobytes("png")
            except (ValueError, RuntimeError, OSError):
                continue
            path = root / "assets" / "crops" / (hashlib.sha256(data).hexdigest()[:24] + ".png")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            image = path.relative_to(root).as_posix()
            ir.add_block(Block(
                id=f"p{number:03d}-review", page=number, order=len(ir.blocks), type=BlockType.FIGURE,
                layout_label="ocr_region_fallback", bbox=[0.,0.,1.,1.],
                content=BlockContent(image_path=image),
                source=SourceInfo(page=number, method=SourceMethod.MIXED, crop=image),
                quality=QualityInfo(needs_review=True, warnings=["本页未识别到正文，已保留原页图像，请对照 PDF。"])))
