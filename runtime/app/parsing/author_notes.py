"""Find author notes on the manuscript title page before joining columns."""
import re
import unicodedata

from app.models.ir import BlockType


TEXT_TYPES = {BlockType.PARAGRAPH, BlockType.FOOTNOTE, BlockType.AUTHORS}
WORD = re.compile(r"[^\W\d_]+", re.UNICODE)
OPENING = re.compile(r"^(?:abstract\b|摘要|(?:I[.．]|1[.．]?)?\s*(?:introduction\b|引言))", re.I)
INSTITUTION = re.compile(
    r"\b(?:universit\w*|school|department|institute|laborator\w*|research|centre|center|"
    r"hospital|faculty|college|corporation|academy)\b|大学|学院|研究所|实验室", re.I)
AFFILIATION = re.compile(
    r"\b(?:is|are|was|were)\s+(?:(?:also|currently|now|formerly)\s+)?"
    r"(?:affiliated\s+(?:with|to)|with|at)\b|就职于|任职于", re.I)
GROUP = re.compile(r"(?:(?:all|both|these|the|first|two|three|co|corresponding)\s+)*authors?"
                   r"|(?:全体|所有|两位)?作者", re.I)
NAME_PARTICLES = {'and', 'van', 'von', 'de', 'del', 'der', 'den', 'da', 'di', 'la', 'et', 'al'}
CORRESPONDENCE = re.compile(r"(?:corresponding\s+authors?|correspondence\s+(?:should\s+be\s+"
                            r"addressed\s+)?to|通讯作者|通信作者)\s*[:：,\-]?\s*", re.I)
CONTRIBUTION = re.compile(r"equal(?:ly)?\s+contribut(?:ion[s]?|ing)(?:\s+authors?)?"
                          r"|(?:co[- ]?)?first authors?|同等贡献|共同第一作者", re.I)
CONTRIBUTED = re.compile(r"\s+(?:have\s+)?contributed\s+equally"
                         r"(?:\s+to\s+(?:this|the)\s+(?:work|paper|article|study|manuscript))?$", re.I)
EMAIL = re.compile(r"[\w.+%\-]+@[\w.\-]+\.[^\W\d_]{2,}", re.UNICODE)
CONTACT_LIST = re.compile(r"(?:e[-\s]?mail\s+(?:address(?:es)?)|e[-\s]?mails?)\s*:\s*(.*)", re.I)
ADDRESS_ENTRY = re.compile(EMAIL.pattern + r"(?:\s*\([^()@\n]{1,90}\))?", re.I)
DOI = re.compile(r'^(?:https?://(?:dx\.)?doi\.org/|doi\s*:\s*)10\.\d{4,9}/\S+', re.I)
PUBLICATION = re.compile(
    r"^(?:(?:received(?:\s+in revised form)?|revised|accepted|available online|published online)\s*:?\s*"
    r"(?:\d{1,4}(?=\s|[/-])|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+\d)|"
    r"(?:\d{4}-[\dX]{4}\s*/?\s*)?©\s*\d{4}|this is an open access article (?:under|distributed))", re.I)


def _text(block):
    return ' '.join(unicodedata.normalize('NFKC', block.content.text or '').split())


def _byline(block):
    text = _text(block)
    if block.type not in {BlockType.AUTHORS, BlockType.PARAGRAPH, BlockType.HEADING} or not text:
        return False
    if '@' in text or INSTITUTION.search(text) or len(text) > 600:
        return False
    words = WORD.findall(text)
    return (block.type is BlockType.AUTHORS or
            re.fullmatch(r'[\u3400-\u9fff]{2,4}(?:\s*[,、，和与]\s*[\u3400-\u9fff]{2,4})+', text) or
            len(words) >= 2 and all(w[0].isupper() or w.casefold() in NAME_PARTICLES
                                    or len(w) == 1 for w in words))


def _names_match(subject, names):
    if GROUP.fullmatch(subject):
        return True
    words = {w.casefold() for w in WORD.findall(subject)} - NAME_PARTICLES
    return bool(words & names) and all(w in names or len(w) == 1 for w in words)


def _author_note(block, names):
    if block.type not in TEXT_TYPES or len(block.bbox) != 4:
        return False
    if block.type is BlockType.PARAGRAPH and block.bbox[1] < .55:
        return False
    text = _text(block).strip('()[]（）*†‡§∗⁎#:：.。 ')
    if CONTRIBUTION.fullmatch(text):
        return True
    contributed = CONTRIBUTED.search(text)
    if contributed:
        return _names_match(text[:contributed.start()], names)
    corresponding = CORRESPONDENCE.match(text)
    if corresponding:
        remainder = text[corresponding.end():]
        if not remainder:
            return True
        person = EMAIL.sub('', remainder).strip(' ,;:()<>')
        return _names_match(person, names) or (not person and bool(EMAIL.search(text)))
    contacts = CONTACT_LIST.fullmatch(_text(block).strip(' *†‡.。'))
    if contacts and EMAIL.search(contacts[1]) and not ADDRESS_ENTRY.sub('', contacts[1]).strip(' ,;.'):
        return True
    email = re.fullmatch(r'(?:e-?mails?\s*:\s*)?(' + EMAIL.pattern + r')', text, re.I)
    if email:
        local = email[1].partition('@')[0].casefold()
        return any(len(name) > 2 and name in local for name in names)
    affiliation = AFFILIATION.search(text)
    if not affiliation or not _names_match(text[:affiliation.start()].strip(), names):
        return False
    address = text[affiliation.end():]
    # A layout box may also contain research prose or a funding statement.
    # A second sentence is safe only when explicitly labelled as contact info.
    sentences = re.split(r'(?<=[.!?。！？])\s+(?=[A-Z(（])', address)
    return bool(INSTITUTION.search(address)) and all(
        re.match(r'\(?\s*(?:corresponding authors?|e-?mails?\s*:|通讯作者|通信作者)', s, re.I)
        for s in sentences[1:])


def _publication_block(block):
    return (block.type in TEXT_TYPES and len(block.bbox) == 4 and block.bbox[1] >= .60
            and (DOI.match(_text(block)) or PUBLICATION.match(_text(block))))


def _is_imprint(block, page):
    if not _publication_block(block):
        return False
    text = _text(block)
    doi = DOI.match(text)
    if doi:
        following = text[doi.end():].strip(' ,;.')
        if following:
            return bool(PUBLICATION.match(following))
        # A DOI alone can also be a cited source in a normal footnote.
        return any(b is not block and _publication_block(b) and
                   PUBLICATION.match(_text(b)) and
                   max(0, b.bbox[1]-block.bbox[3], block.bbox[1]-b.bbox[3]) <= .035
                   and min(b.bbox[2],block.bbox[2]) > max(b.bbox[0],block.bbox[0]) for b in page)
    return True


def _join_publication_notes(page, notes):
    """Unify adjacent imprints only where two extraction boxes repeat the same words."""
    result = []
    for block in notes:
        previous = result[-1] if result else None
        if (previous and _publication_block(previous) and _publication_block(block)
                and abs(previous.bbox[0]-block.bbox[0]) < .03
                and -.025 <= block.bbox[1]-previous.bbox[3] <= .025):
            left, right = previous.content.text.split(), block.content.text.split()
            overlap = next((n for n in range(min(len(left),len(right)),4,-1)
                            if left[-n:] == right[:n]), 0)
            if overlap:
                regions = []
                for part in (previous, block):
                    for box in part.source.regions or [dict(page=part.page, bbox=part.bbox)]:
                        regions.append(dict({'block_id':part.id, 'text':part.source.text or part.content.text}, **box))
                previous.source.regions = regions
                previous.content.text = ' '.join(left + right[overlap:])
                previous.source.text = previous.content.text
                previous.content.inline_math.extend(block.content.inline_math)
                page.remove(block)
                continue
        result.append(block)
    return result


def collect_author_notes(page):
    """Return notes keyed by their byline, preserving each physical block and ID."""
    opening = next((i for i, b in enumerate(page) if b.type is BlockType.ABSTRACT
                    or OPENING.match(_text(b)) or b.type is BlockType.HEADING and
                    ''.join(_text(b).casefold().split()) in {'abstract','articleinfoabstract'}), None)
    if opening is None:
        return {}
    # A journal submission may have multiple cover sheets before the article.
    titles = [i for i, b in enumerate(page[:opening]) if b.type is BlockType.DOCUMENT_TITLE]
    if not titles:
        titles = [i for i, b in enumerate(page[:opening]) if b.type is BlockType.HEADING
                  and len(_text(b).split()) >= 3 and len(b.bbox) == 4 and b.bbox[1] < .4]
    if not titles:
        return {}
    front = page[titles[-1] + 1:opening]
    bylines = [b for b in front if _byline(b)]
    if not bylines:
        return {}
    names = {w.casefold() for b in bylines for w in WORD.findall(_text(b))} - NAME_PARTICLES
    notes = [b for b in page[opening + 1:] if _author_note(b, names) or _is_imprint(b, page)]
    if not notes:
        return {}
    notes = _join_publication_notes(page, notes)
    affiliations = [b for b in front if b.type in TEXT_TYPES and INSTITUTION.search(_text(b))]
    if (page[titles[-1]].type is BlockType.HEADING and affiliations and any(_publication_block(b) for b in notes)
            and not any(b.type is BlockType.DOCUMENT_TITLE for b in page[:opening])):
        page[titles[-1]].type = BlockType.DOCUMENT_TITLE
        page[titles[-1]].heading_level = None
    for block in bylines + affiliations + notes:
        block.type, block.heading_level = BlockType.AUTHORS, None
        block.anchor_id = block.anchor_kind = block.placement = None
    # Keep affiliations already printed under the byline before newly moved notes.
    anchor = next(b for b in reversed(front) if b in bylines or b in affiliations)
    return {anchor.id: notes}
