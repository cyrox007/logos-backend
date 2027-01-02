"""Bounded, passive parallel flow structure. Invalid markers degrade to ordinary lists."""
from dataclasses import dataclass, field
from html.parser import HTMLParser

KINDS = frozenset({'flow-lanes', 'flow-lane'})
_VOID = frozenset({'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'param', 'source', 'track', 'wbr'})
_INLINE = frozenset({'strong', 'b', 'em', 'i', 'u', 's', 'sub', 'sup', 'code', 'br', 'a'})


@dataclass
class _Node:
    tag: str
    marker: str | None = None
    children: list = field(default_factory=list)
    position: tuple[int, int] | None = None

    def significant(self):
        return [x for x in self.children if not isinstance(x, str) or x.strip()]


def _inline(node, level=0):
    if isinstance(node, str):
        return True
    return (level < 6 and node.marker is None and node.tag in _INLINE
            and all(_inline(x, level + 1) for x in node.children))


def _has_text(nodes):
    for child in nodes:
        if isinstance(child, str):
            if child.strip() and child.strip() != '↓':
                return True
        elif _has_text(child.children):
            return True
    return False


def _step(node):
    if not isinstance(node, _Node) or node.tag != 'li' or node.marker is not None:
        return False
    items = node.significant()
    # A direct leading <b> is the reserved literal-arrow slot. It cannot be
    # arbitrary bold prose or a hidden/generated edge label.
    first_element = next((x for x in items if isinstance(x, _Node)), None)
    if first_element is not None and first_element.tag == 'b':
        if first_element is not items[0] or first_element.children != ['↓']:
            return False
    # Optional literal arrow, inline label and optional description paragraphs.
    return bool(items) and all(_inline(x) or (isinstance(x, _Node) and x.tag == 'p'
                 and x.marker is None and all(_inline(z) for z in x.children)) for x in items) and _has_text(items)


def _validate(outer):
    lanes = outer.significant()
    if not 2 <= len(lanes) <= 3:
        return set()
    marks = {outer.position}
    for lane in lanes:
        if not isinstance(lane, _Node) or lane.tag != 'li' or lane.marker is not None:
            return set()
        parts = lane.significant()
        if len(parts) not in (1, 2):
            return set()
        if len(parts) == 2:
            heading = parts[0]
            if (not isinstance(heading, _Node) or heading.tag != 'strong'
                    or not _inline(heading) or not _has_text(heading.children)):
                return set()
        inner = parts[-1]
        if not isinstance(inner, _Node) or inner.tag != 'ol' or inner.marker != 'flow-lane':
            return set()
        steps = inner.significant()
        if not 1 <= len(steps) <= 12 or not all(_step(x) for x in steps):
            return set()
        marks.add(inner.position)
    return marks


class _Lanes(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.nodes = []
        self.figures = []
        self.seen = set()
        self.valid = set()
        self.count = 0
        self.bad = False

    def handle_starttag(self, tag, attrs):
        values = [value for name, value in attrs if name == 'data-logos-block']
        relevant = any(value in KINDS for value in values)
        pos = self.getpos()
        if self.figures and len(self.stack) == self.figures[-1]['depth']:
            self.figures[-1]['children'].append(tag)
        if tag == 'figure':
            self.figures.append({'depth': len(self.stack) + 1, 'children': [], 'marks': set()})
        if relevant:
            self.seen.add(pos)
        marker = values[0] if len(values) == 1 and values[0] in KINDS and tag == 'ol' else None
        if self.nodes:
            self.count += 1
            if self.count > 384 or len(self.nodes) > 12 or (relevant and not marker):
                self.bad = True
            # Bound memory even for malformed content; keep only stack depth until its outer closes.
            node = _Node(tag, marker, position=pos if relevant else None)
            if not self.bad:
                self.nodes[-1].children.append(node)
            if tag not in _VOID:
                self.nodes.append(node)
        elif marker == 'flow-lanes' and self.stack and self.stack[-1] == 'figure':
            self.nodes = [_Node(tag, marker, position=pos)]
            self.count = 1
            self.bad = False
        if tag not in _VOID:
            self.stack.append(tag)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in _VOID:
            if self.nodes:
                self.bad = True
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if self.nodes:
            if self.nodes[-1].tag != tag:
                self.bad = True
                self.nodes.clear()
            else:
                node = self.nodes.pop()
                if not self.nodes and not self.bad and self.figures:
                    self.figures[-1]['marks'].update(_validate(node))
        if (tag == 'figure' and self.figures and self.stack and self.stack[-1] == tag
                and len(self.stack) == self.figures[-1]['depth']):
            figure = self.figures.pop()
            if figure['children'] in (['figcaption', 'ol'], ['figcaption', 'p', 'ol']):
                self.valid.update(figure['marks'])
        if self.stack and self.stack[-1] == tag:
            self.stack.pop()
        elif tag in self.stack:
            # Unrelated malformed HTML must not change how legacy markup renders.
            while self.stack and self.stack.pop() != tag:
                pass
            while self.figures and self.figures[-1]['depth'] > len(self.stack):
                self.figures.pop()

    def handle_data(self, data):
        if self.figures and len(self.stack) == self.figures[-1]['depth'] and data.strip():
            self.figures[-1]['children'].append('text')
        if self.nodes and not self.bad:
            self.nodes[-1].children.append(data)

    def handle_comment(self, data):
        if self.nodes:
            self.bad = True
        if self.figures and len(self.stack) == self.figures[-1]['depth']:
            self.figures[-1]['children'].append('comment')

    handle_decl = handle_comment
    handle_pi = handle_comment
    unknown_decl = handle_comment


def lane_markers(content):
    """Return (all explicit marker positions, structurally valid positions)."""
    if 'flow-lane' not in content.lower():
        return set(), set()
    parser = _Lanes()
    parser.feed(content)
    parser.close()
    return parser.seen, parser.valid
