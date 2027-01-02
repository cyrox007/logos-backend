"""Deterministic editor-only readability preflight of the passive reading HTML."""
from dataclasses import dataclass, field
from html.parser import HTMLParser
import re
from components.flow_lanes import lane_markers

POLICY = 'v1'
TARGET = 350
WARN = 500
REVIEW = 600
LONG_PARAGRAPH = 70
_WORD = re.compile(r"[^\W_]+(?:[-’'][^\W_]+)*", re.UNICODE)
_NOTE = re.compile(r'logos-section-note-[a-f0-9]{32}\Z')
_NUMBERED_NOTE = re.compile(r'(?:logos-section-)?(?:(md|docx)-)?note-([1-9][0-9]{0,5})\Z')
_REFERENCE_ID = {
    'md': re.compile(r'(?:logos-section-)?md-ref-[1-9][0-9]{0,5}\Z'),
    'docx': re.compile(r'(?:logos-section-)?docx-block-[1-9][0-9]{0,5}\Z'),
    None: re.compile(r'(?:logos-section-)?ref-[1-9][0-9]{0,5}(?:-[1-9][0-9]{0,5}){0,3}\Z'),
}
_RETURN_MARKERS = frozenset({'↩', '↩︎', '↩️'})
_IMAGE = re.compile(r'/api/editor/media/[a-f0-9-]{36}/preview\Z')
_BLOCKS = frozenset({'p','h2','h3','h4','h5','h6','ol','ul','li','table','tr','th','td','figure','figcaption','blockquote','pre','br'})
_HEADINGS = frozenset({'h2','h3','h4','h5','h6'})
_VISUALS = frozenset({'figure','img','table','ol','blockquote'})
_VOID = frozenset({'br','img','hr','input','meta','link','area','base','col','embed','param','source','track','wbr'})
_GENERIC_IMAGE_TEXT = {'image','photo','picture','illustration','изображение','картинка','фото','иллюстрация','рисунок','placeholder','заглушка'}


def words(text):
    return len(_WORD.findall(text))


@dataclass
class _Node:
    tag: str
    attrs: dict = field(default_factory=dict)
    children: list = field(default_factory=list)
    offset: int = -1
    opening: str = ''
    ordinal: int = 0


class _Tree(HTMLParser):
    def __init__(self, value):
        super().__init__(convert_charrefs=True)
        self.root = _Node('root')
        self.stack = [self.root]
        self.nodes = []
        self.invalid = False
        self.lines = [0] + [m.end() for m in re.finditer('\n', value)]
        self.feed(value)
        self.close()
        if len(self.stack) != 1:
            self.invalid = True

    def handle_starttag(self, tag, attrs):
        line, column = self.getpos()
        keys = [name for name, _ in attrs]
        if any(keys.count(key) > 1 for key in ('id', 'href', 'data-logos-block')):
            self.invalid = True
        node = _Node(tag, dict(attrs), offset=self.lines[line-1]+column,
                     opening=self.get_starttag_text(), ordinal=len(self.nodes)+1)
        self.nodes.append(node)
        self.stack[-1].children.append(node)
        if tag not in _VOID:
            self.stack.append(node)
            if len(self.stack) > 128:
                self.invalid = True

    def handle_endtag(self, tag):
        if tag in _VOID:
            return
        if len(self.stack) > 1 and self.stack[-1].tag == tag:
            self.stack.pop()
        else:
            # Canonical output can contain ill-formed legacy fragments. Do not
            # silently credit their uncertain visual structure.
            self.invalid = True

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def _walk(node):
    stack = [node]
    while stack:
        item = stack.pop()
        if not isinstance(item, _Node):
            yield item
            continue
        yield item
        stack.extend(reversed(item.children))


def _text(node, omitted=frozenset()):
    # Inline markup does not split a word. Explicit block boundaries do.
    parts = []
    stack = [(node, False)]
    while stack:
        item, closing = stack.pop()
        if not isinstance(item, _Node):
            parts.append(item)
            continue
        if item.ordinal in omitted:
            parts.append(' ')
            continue
        if item.tag in _BLOCKS:
            parts.append(' ')
        if not closing:
            stack.append((item, True))
            stack.extend((child, False) for child in reversed(item.children))
    return ''.join(parts)


def _direct(node, tag):
    return [child for child in node.children if isinstance(child, _Node) and child.tag == tag]


def _footnotes(tree):
    """Recognize only notes actually linked in the canonical reading markup.

    The native editor uses a top-level UUID note paragraph and p/sup/a [*];
    its reader builds return links. Markdown and DOCX converters, as well as
    the archived numbered-note form, have root ordered-list definitions and
    reciprocal fragment links to identified reference blocks. A note-like
    prefix, ordinary cross-reference or bibliography list alone proves nothing.
    """
    parents = {}
    anchors = {}
    duplicate_ids = set()
    for node in [tree.root, *tree.nodes]:
        for child in node.children:
            if isinstance(child, _Node):
                parents[child.ordinal] = node
        ident = node.attrs.get('id')
        if ident:
            if ident in anchors:
                duplicate_ids.add(ident)
            anchors[ident] = node

    definitions = {}
    for paragraph in _direct(tree.root, 'p'):
        ident = paragraph.attrs.get('id', '')
        if _NOTE.fullmatch(ident) and ident not in duplicate_ids and words(_text(paragraph)):
            definitions[ident] = (paragraph, 'native', None)
    for listing in _direct(tree.root, 'ol'):
        if listing.attrs.get('data-logos-block'):
            continue
        for item in _direct(listing, 'li'):
            ident = item.attrs.get('id', '')
            match = _NUMBERED_NOTE.fullmatch(ident)
            if match and ident not in duplicate_ids:
                definitions[ident] = (item, match.group(1), match.group(2))

    candidate_nodes = {item.ordinal for item, _, _ in definitions.values()}
    native = set()
    numbered = {}
    for anchor in (node for node in tree.nodes if node.tag == 'a'):
        href = anchor.attrs.get('href', '')
        if not href.startswith('#') or href[1:] not in definitions:
            continue
        ident = href[1:]
        definition, kind, number = definitions[ident]
        parent = parents.get(anchor.ordinal)
        sup = parent is not None and parent.tag == 'sup'
        lineage = []
        while parent is not None and parent.tag != 'root':
            lineage.append(parent)
            parent = parents.get(parent.ordinal)
        if any(node.ordinal in candidate_nodes for node in lineage):
            continue
        if kind == 'native':
            if sup and _text(anchor) == '[*]' and any(node.tag == 'p' for node in lineage):
                native.add(definition.ordinal)
            continue
        if _text(anchor) != '[' + number + ']' or (kind in {'md', 'docx'} and not sup):
            continue
        reference = next((node for node in lineage
                          if node.tag in _HEADINGS | {'p', 'li'}
                          and _REFERENCE_ID[kind].fullmatch(node.attrs.get('id', ''))
                          and node.attrs['id'] not in duplicate_ids), None)
        if reference is None or reference.ordinal >= definition.ordinal:
            continue
        numbered.setdefault(ident, []).append((reference.attrs['id'], anchor.ordinal))

    excluded = set(native)
    markers = set()
    for ident, refs in numbered.items():
        definition, _, _ = definitions[ident]
        backlinks = [node for node in _walk(definition)
                     if isinstance(node, _Node) and node.tag == 'a'
                     and _text(node) in _RETURN_MARKERS]
        targets = {node.attrs.get('href', '') for node in backlinks}
        wanted = {'#' + ref for ref, _ in refs}
        # Every return arrow must go to a real reference block and every such
        # block must be linked back. Repeated markers in one block are valid.
        if targets != wanted or not words(_text(definition, {node.ordinal for node in backlinks})):
            continue
        excluded.add(definition.ordinal)
        markers.update(marker for _, marker in refs)
    return excluded, markers


def _meaningful_image_label(value):
    value=(value or '').strip().casefold()
    return words(value)>0 and value not in _GENERIC_IMAGE_TEXT and not re.fullmatch(r'\S+\.(png|jpe?g|webp|gif|svg)',value)


def _visual(node, lane_offsets):
    if node.attrs.get('data-readability-hidden')=='true':
        return None, []
    nested = [n for n in _walk(node) if isinstance(n,_Node)]
    if node.tag == 'figure':
        # The existing lane validator alone establishes the allowed structure.
        # Readability additionally needs real lexical content in every step;
        # decorative punctuation, hidden marks and empty labels get no credit.
        lanes = [outer for outer in _direct(node, 'ol') if
                 outer.attrs.get('data-logos-block') == 'flow-lanes' and outer.offset in lane_offsets]
        if len(lanes) == 1 and not any(n.attrs.get('data-readability-hidden') == 'true' for n in nested):
            steps = [step for lane in _direct(lanes[0], 'li')
                     for inner in _direct(lane, 'ol') if inner.offset in lane_offsets
                     for step in _direct(inner, 'li')]
            if steps and all(words(_text(step)) for step in steps):
                return 'flow_lanes', []
    if node.tag in ('figure','img'):
        images=[n for n in nested if n.tag=='img' and _IMAGE.fullmatch(n.attrs.get('src','')) and n.attrs.get('data-readability-hidden')!='true']
        captions=[n for n in _direct(node,'figcaption') if words(_text(n))]
        caption=any(_meaningful_image_label(_text(c)) for c in captions)
        if not images:
            return None, []
        notices=[]
        if any(not _meaningful_image_label(n.attrs.get('alt','')) for n in images):notices.append('image_alt')
        if not caption:notices.append('image_caption')
        # A decorative or unlabeled image is not evidence that the author
        # supplied a useful illustration; a meaningful caption can establish
        # context, but missing alt remains a separate accessibility warning.
        useful=caption or any(_meaningful_image_label(n.attrs.get('alt','')) for n in images)
        return ('image' if useful else None), notices
    if node.tag=='table':
        rows=[n for n in nested if n.tag=='tr']
        if len(rows)<2 or any(n is not node and n.tag=='table' for n in nested):return None,[]
        cells=[[n for n in r.children if isinstance(n,_Node) and n.tag in ('td','th')] for r in rows]
        width=len(cells[0])
        if width>=2 and all(len(row)==width and sum(words(_text(cell))>0 for cell in row)>=2 for row in cells):
            return 'table',[]
    if node.tag=='ol' and node.attrs.get('data-logos-block') in ('flow','flow-graph'):
        rows=_direct(node,'li')
        if len(rows)>=2 and all(words(_text(row)) and not any(isinstance(n,_Node) and n.tag in ('ol','ul') for n in _walk(row)) for row in rows):
            return 'flow',[]
    if node.tag=='blockquote' and node.attrs.get('data-logos-block')=='callout':
        if any(words(_text(n)) for n in _direct(node,'strong')) and any(words(_text(n)) for n in _direct(node,'p')):
            return 'callout',[]
    return None,[]


def analyze_html(html):
    """Return metrics + annotated private preview only. Never return author HTML publicly."""
    tree=_Tree(html)
    excluded, note_markers = _footnotes(tree) if not tree.invalid else (set(), set())
    _, valid_lanes = lane_markers(html) if not tree.invalid else (set(), set())
    lane_offsets = {tree.lines[line-1] + column for line, column in valid_lanes}
    prose=0;visuals=0;largest=0;interval=0;interval_from=1;interval_target=None
    heading='';heading_anchor=None;gap_heading='';gap_anchor=None;problems=[];markers={};visual_kinds={};long_paragraphs=0
    def located(node):
        if node is None or node.offset<0:return None
        marker=f'r{node.ordinal}';markers[node.ordinal]=(node,marker);return marker
    def issue(code, level, node, count=None, start=None, end=None, section=None, anchor=None):
        if len(problems)>=200:
            if level!='review':return
            replace=next((index for index in range(len(problems)-1,-1,-1) if problems[index]['level']!='review'),None)
            if replace is None:return
            problems.pop(replace)
        item={'code':code,'level':level,'target':located(node),'heading':heading if section is None else section,'heading_anchor':heading_anchor if section is None else anchor}
        if count is not None:item.update(words=count,start_word=start,end_word=end)
        problems.append(item)
    def finish_gap():
        nonlocal largest,interval,interval_from,interval_target,gap_heading,gap_anchor
        largest=max(largest,interval)
        if interval>WARN:
            issue('visual_gap','review' if interval>REVIEW else 'warning',interval_target,interval,interval_from,prose,gap_heading,gap_anchor)
        interval=0;interval_from=prose+1;interval_target=None
    def add_text(value,node):
        nonlocal prose,interval,interval_target,long_paragraphs,gap_heading,gap_anchor
        count=words(value)
        if not count:return
        before=prose;prose+=count;interval+=count
        if before==interval_from-1:
            interval_target=node;gap_heading=heading;gap_anchor=heading_anchor
        if node is not None and node.tag=='p' and count>LONG_PARAGRAPH:
            long_paragraphs+=1;issue('long_paragraph','warning',node,count,before+1,prose)
    # Top-level segmentation and recursive descent without recursion. Outer
    # valid visual owns its caption/cells and does not inflate prose gaps.
    stack=[(child,None,False) for child in reversed(tree.root.children)] if not tree.invalid else [(_text(tree.root),None,False)]
    while stack:
        node,parent,hidden=stack.pop()
        if not isinstance(node,_Node):
            add_text(node,parent);continue
        if node.ordinal in excluded or node.ordinal in note_markers:continue
        hidden=hidden or node.attrs.get('data-readability-hidden')=='true'
        if node.tag in _HEADINGS:
            heading=_text(node, note_markers).strip()[:160];heading_anchor=node.attrs.get('id');add_text(_text(node, note_markers),node);continue
        kind,notices=_visual(node, lane_offsets) if node.tag in _VISUALS and not tree.invalid and not hidden and not (node.tag=='img' and parent is not None and parent.tag=='figure') else (None,[])
        for notice in notices:issue(notice,'warning',node)
        if kind:
            finish_gap();visuals+=1;visual_kinds[kind]=visual_kinds.get(kind,0)+1;continue
        if node.tag=='p' and not any(isinstance(n,_Node) and n.tag in _VISUALS for n in _walk(node) if n is not node):
            add_text(_text(node, note_markers),node);continue
        if node.tag not in _VISUALS and node.tag not in _BLOCKS and not any(isinstance(n,_Node) and n.tag in _BLOCKS|_VISUALS for n in _walk(node) if n is not node):
            add_text(_text(node, note_markers),parent or node);continue
        stack.extend((child,node,hidden) for child in reversed(node.children))
    finish_gap()
    if tree.invalid:issue('malformed_html','review',None)
    # A report with >200 individual paragraph warnings still never hides the
    # mandatory gate: largest interval and malformed condition are independent.
    requires_review=largest>REVIEW or tree.invalid
    insertions=[]
    for node,marker in markers.values():
        end=node.offset+len(node.opening)-1
        if end>=0 and html[end:end+1]=='>':insertions.append((end,f' data-logos-readability="{marker}"'))
    preview=html
    for pos,value in sorted(insertions,reverse=True):preview=preview[:pos]+value+preview[pos:]
    report={'policy':POLICY,'target_words':TARGET,'warning_words':WARN,'review_words':REVIEW,
            'prose_words':prose,'visuals':visuals,'visual_kinds':visual_kinds,'max_visual_gap':largest,
            'long_paragraphs':long_paragraphs,'requires_review':requires_review,'issues':problems}
    return report,preview


def analyze_draft(session, current):
    """Use exactly the existing reading sanitizer and available editor assets.

    Source hidden attributes are stripped by the ordinary reader. They cannot
    earn visual credit in preflight; their surviving text still counts as prose.
    No user-provided HTML attribute is added to the private preview.
    """
    from components.editorial_drafts import _ReadingHtml, _parse_reading_html
    from components.editorial_media import available_editor_images
    first=_parse_reading_html(current.content, collect_images=True)
    available=available_editor_images(session,first.image_ids) if first.image_ids else frozenset()

    lane_positions = first.lane_positions

    class AnalysisReadingHtml(_ReadingHtml):
        def __init__(self):
            super().__init__(collect_images=True,available_images=available,lane_positions=lane_positions)
            self.raw_stack=[];self.hidden_starts=[];self.tainted=False

        def handle_starttag(self,tag,attrs):
            values=dict(attrs)
            parent_hidden=self.raw_stack[-1][1] if self.raw_stack else False
            inside_lane=(self.raw_stack[-1][2] if self.raw_stack else False) or self.getpos() in lane_positions
            hidden=parent_hidden or 'hidden' in values or (values.get('aria-hidden') or '').lower()=='true' or bool(re.search(r'(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden)\b',(values.get('style') or ''),re.I))
            if tag not in _VOID:self.raw_stack.append((tag,hidden,inside_lane))
            before=len(self.parts)
            super().handle_starttag(tag,attrs)
            if (tag in _VISUALS or inside_lane) and (hidden or self.tainted) and len(self.parts)>before:
                self.hidden_starts.append(before)

        def handle_endtag(self,tag):
            if tag not in _VOID:
                if self.raw_stack and self.raw_stack[-1][0]==tag:self.raw_stack.pop()
                else:self.tainted=True
            super().handle_endtag(tag)

    parser=AnalysisReadingHtml();parser.feed(current.content);parser.close()
    for position in parser.hidden_starts:
        part=parser.parts[position]
        if part.startswith('<') and part.endswith('>'):
            parser.parts[position]=part[:-1]+' data-readability-hidden="true">'
    report,preview=analyze_html(''.join(parser.parts))
    report.update(publication_id=str(current.publication_id),version=current.version,state_version=current.state_version)
    return report,preview.replace(' data-readability-hidden="true"','')


class ReadabilityReviewRequired(ValueError):
    def __init__(self, report):
        super().__init__('Проверьте читабельность этой редакции и явно укажите основание публикации.')
        self.report=report


def review_reason(value):
    if value is None:return ''
    if not isinstance(value,str) or len(value)>1000 or '\0' in value:
        raise ValueError('Основание проверки читабельности: до 1000 символов')
    return value.strip()
