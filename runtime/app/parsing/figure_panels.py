"""Recover a shared figure from the original PDF, including its vector legend."""
import re

import pymupdf

from app.models.ir import BlockType


FIGURE_NUMBER = re.compile(r'^\s*(?:fig(?:ure)?\.?\s*|图\s*)(S?\d+[a-z]?|[IVXLCDM]+)(?=[.:\s：、(]|$)', re.I)
PANELS = re.compile(r'\b(?:panels?|subfigures?)\b|\([a-z]\s*[-–—,]\s*[a-z]\)|'
                    r'\([a-z]\).*?\([a-z]\)|\b(?:left and right|top and bottom)\b|[子分]图', re.I)
PANEL_LABEL = re.compile(r'^\s*\([a-z0-9]{1,2}\)\s*$', re.I)


def _rect(block, page):
    return pymupdf.Rect([v*s for v,s in zip(block.bbox,(page.rect.width,page.rect.height)*2)])


def _crop_box(page, members, caption, others):
    panels = [_rect(b,page) for b in members]
    bounds = pymupdf.Rect(panels[0])
    for rect in panels[1:]:
        bounds |= rect
    cap = _rect(caption,page)
    w,h = page.rect.width,page.rect.height
    if bounds.y1 > cap.y0+.005*h or cap.y0-bounds.y1 > .085*h:
        return None
    explicit = PANELS.search(caption.content.text or '')
    if not explicit and (cap.x0 > bounds.x0+.025*w or cap.x1 < bounds.x1-.025*w):
        return None
    if bounds.x1 < cap.x0 or cap.x1 < bounds.x0:
        return None
    # Disconnected rows or columns can be separate nearby illustrations.
    for axis,max_gap in [(0,.10*w),(1,.075*h)]:
        intervals = sorted((b[axis],b[axis+2]) for b in panels)
        edge = intervals[0][1]
        for start,end in intervals[1:]:
            if start-edge > max_gap:
                return None
            edge = max(edge,end)
    window = pymupdf.Rect(min(bounds.x0,cap.x0)-.008*w, bounds.y0-.035*h,
                          max(bounds.x1,cap.x1)+.008*w, cap.y0-.002*h) & page.rect
    for block in others:
        if len(block.bbox) != 4:
            continue
        rect = _rect(block,page)
        if rect.x0 >= window.x1 or rect.x1 <= window.x0:
            continue
        if rect.y1 <= bounds.y0:
            window.y0 = max(window.y0, rect.y1)
        elif window.intersects(rect):
            return None
    # Labels can be vector outlines, absent from both text boxes and images.
    # Include actual ink in the verified figure area, stopping before its caption.
    for kind, coords in page.get_bboxlog():
        ink = pymupdf.Rect(coords)
        if kind != 'ignore-text' and not ink.is_empty and window.contains(ink):
            bounds |= ink
    return bounds & page.rect


def group_figure_panels(page, blocks, root, crop):
    combined, consumed = {}, set()
    for i, caption in enumerate(blocks):
        if caption.type is not BlockType.CAPTION or not FIGURE_NUMBER.match(caption.content.text or ''):
            continue
        members = []
        for block in reversed(blocks[:i]):
            if not (block.type is BlockType.FIGURE and block.layout_label == 'picture' or
                    block.type is BlockType.PARAGRAPH and PANEL_LABEL.fullmatch(block.content.text or '')):
                break
            members.append(block)
        members.reverse()
        panels = [b for b in members if b.type is BlockType.FIGURE]
        if len(panels)<2 or not all(len(b.bbox)==4 for b in members):
            continue
        member_ids = {b.id for b in members}
        others = [b for b in blocks if b.id not in member_ids and b is not caption]
        # Two captions beneath side-by-side plots imply independent figures.
        if any(b.type is BlockType.CAPTION and FIGURE_NUMBER.match(b.content.text or '')
               and len(b.bbox)==4 and abs(b.bbox[1]-caption.bbox[1]) < .035 for b in others):
            continue
        box = _crop_box(page, members, caption, others)
        if box is None:
            continue
        figure = panels[0].model_copy(deep=True)
        figure.bbox = [v/s for v,s in zip(box,(page.rect.width,page.rect.height)*2)]
        figure.content.image_path = crop(page,box,root,figure.id+'-composite')
        figure.source.regions = [
            {**r,'block_id':b.id,'text':b.source.text} for b in members
            for r in b.source.regions or [{'page':b.page,'bbox':b.bbox}]]
        figure.layout_label = 'picture-group'
        combined[members[0].id] = figure
        consumed.update(member_ids)
    return [combined.get(b.id,b) for b in blocks if b.id in combined or b.id not in consumed]
