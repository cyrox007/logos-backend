"""M13.2 bounded Markdown to canonical passive note HTML; never render raw parser HTML."""
from hashlib import sha256
from html import escape
import re
from markdown_it import MarkdownIt
from mdit_py_plugins.footnote import footnote_plugin
from components.editorial_drafts import _ReadingHtml
from components.editorial_article_import import _ImportSource

PARSER='markdown-it-py/4.4.0+mdit-py-plugins/0.8.0'; POLICY=2
MAX_BYTES=131072; MAX_TOKENS=8000; MAX_DEPTH=16
RESERVED=('md-note-','md-ref-','md-heading-')
ANCHOR=re.compile(r'[a-z][a-z0-9]*(?:-[a-z0-9]+)*')
EXPLICIT=re.compile(r'\s+\{#([a-z][a-z0-9]*(?:-[a-z0-9]+)*)\}$')
FOOTDEF=re.compile(r'^ {0,3}\[\^([^\]\n]+)\]:')

class MarkdownDiagnostic(ValueError):
    def __init__(self,reason,line=None):
        super().__init__('Unsupported Markdown construct');self.reason=reason;self.line=line


def fail(reason,token=None):
    raise MarkdownDiagnostic(reason,token.map[0]+1 if token is not None and token.map else None)


def row_cells(line):
    # GFM table separators are unescaped pipes, including inside code spans.
    # Reject actual excess/missing cells before markdown-it can truncate/pad.
    line=line.strip();parts=[''];escaped=False
    for char in line:
        if escaped:parts[-1]+=char;escaped=False;continue
        if char=='\\':parts[-1]+=char;escaped=True
        elif char=='|':parts.append('')
        else:parts[-1]+=char
    if line.startswith('|'):parts=parts[1:]
    if len(parts)>1 and not parts[-1] and line.endswith('|'):parts=parts[:-1]
    return len(parts)


def convert_markdown(source):
    if not isinstance(source,str) or not source.strip() or len(source.encode('utf-8'))>MAX_BYTES:fail('size')
    lines=source.splitlines()
    if len(lines)>4096 or any(len(line)>8192 for line in lines):fail('size')
    # HTML is tokenized only to reject it explicitly; no markdown-it renderer,
    # plugin renderer, sanitizer bypass, or remote fetch is invoked.
    md=MarkdownIt('commonmark',{'html':True,'maxNesting':20,'linkify':False,'typographer':False,'store_labels':True}).enable('table').enable('strikethrough').use(footnote_plugin,inline=False)
    # Tokenize invalid destinations rather than silently treating them as text.
    # All actual hrefs below must pass existing Logos exact URL policy.
    md.validateLink=lambda url: True
    md.normalizeLink=lambda url: url
    env={}
    try:tokens=md.parse(source,env)
    except (ValueError,RecursionError):fail('parse')
    flat=[t for parent in tokens for t in (parent,*(parent.children or []))]
    if len(flat)>MAX_TOKENS or any(t.level>MAX_DEPTH for t in flat):fail('depth')
    if env.get('duplicate_refs'):fail('duplicate_reference')
    used_labels={t.meta.get('label') for t in flat if t.type=='link_open' and t.meta.get('label')}
    if set(env.get('references',{}))-used_labels:fail('unused_reference')
    foot_env=env.get('footnotes',{});foot_refs=foot_env.get('refs',{})
    if any(v<0 for v in foot_refs.values()):fail('unused_footnote')
    code_lines=set(i for t in tokens if t.type in ('fence','code_block') and t.map for i in range(*t.map))
    defs={}
    for i,line in enumerate(lines):
        if i in code_lines:continue
        found=FOOTDEF.match(line)
        if found:defs[found[1]]=defs.get(found[1],0)+1
        if re.match(r'^\s*(?:>\s*){17,}',line) or re.match(r'^ {65,}',line):fail('depth')
    if any(n!=1 for n in defs.values()) or set(defs)!={k[1:] for k in foot_refs}:fail('duplicate_or_unsupported_footnote')
    headings=[t for t in tokens if t.type=='heading_open'];shift=int(any(t.tag=='h1' for t in headings))
    if len(headings)>256 or any(int(t.tag[1])+shift>6 for t in headings):fail('heading_depth')
    if len(foot_refs)>128:fail('footnote_limit')
    # First pass constructs explicit stable heading/block anchor targets and
    # all footnote return destinations, before emitting any HTML.
    anchors=set();heading_ids={};reference_ids={};foot_back={};inline_wrapper={};block_ids={};heading_shift=shift
    counts={'headings':0,'tables':0,'table_cells':0,'footnotes':len(foot_refs),'footnote_refs':0,'links':0,'code_blocks':0,'paragraphs':0,'lists':0,'quotes':0}
    block_stack=[];heading_no=0;ref_no=0
    for i,t in enumerate(tokens):
        if t.type=='heading_open':
            heading_no+=1;child=tokens[i+1];plain=''.join(c.content for c in child.children or [] if c.type in ('text','code_inline'));explicit=EXPLICIT.search(plain)
            if explicit:
                final=(child.children or [])[-1]
                if final.type!='text' or not EXPLICIT.search(final.content):fail('heading_anchor',t)
                anchor=explicit.group(1)
                if anchor.startswith(RESERVED) or len(anchor)>64 or anchor in anchors:fail('heading_anchor',t)
                final.content=EXPLICIT.sub('',final.content)
            else:
                slug=re.sub('[^a-z0-9]+','-',plain.casefold()).strip('-');anchor=slug if ANCHOR.fullmatch(slug) and len(slug)<=58 and not slug.startswith(RESERVED) else f'md-heading-{heading_no}'
                original=anchor;n=2
                while anchor in anchors:anchor=f'{original}-{n}';n+=1
            anchors.add(anchor);heading_ids[i]=anchor
        if t.type in ('paragraph_open','heading_open','th_open','td_open'):block_stack.append(i)
        elif t.type in ('paragraph_close','heading_close','th_close','td_close'):
            if block_stack:block_stack.pop()
        if t.type=='tr_open':
            end=i+1
            while end<len(tokens) and tokens[end].type!='tr_close':end+=1
            cells=sum(x.type in ('th_open','td_open') for x in tokens[i:end])
            if not t.map or row_cells(lines[t.map[0]])!=cells:fail('table_shape',t)
        if t.type!='inline':continue
        refs=[c for c in t.children or [] if c.type=='footnote_ref']
        if refs:
            if not block_stack:fail('footnote_location',t)
            block=block_stack[-1];parent=tokens[block]
            if parent.type=='heading_open':refid=heading_ids[block]
            else:
                ref_no+=1;refid=f'md-ref-{ref_no}';anchors.add(refid)
                if parent.type in ('th_open','td_open'):inline_wrapper[i]=refid
                else:block_ids[block]=refid
            for c in refs:
                identity=(c.meta['id'],c.meta.get('subId',0));reference_ids[identity]=refid;foot_back[identity]=refid
    for t in tokens:
        if t.type=='footnote_open':anchors.add(f"md-note-{t.meta['id']+1}")
    out=[];stack=[]
    def tag_open(name,attrs=''):
        if len(stack)>=20:fail('depth')
        out.append(f'<{name}{attrs}>');stack.append(name)
    def tag_close(name):
        if not stack or stack[-1]!=name:fail('structure')
        stack.pop();out.append(f'</{name}>')
    def inline(children,parent):
        for c in children or []:
            typ=c.type
            if typ=='text':
                if re.search(r'\[\^[^\]]+\]|\]\[[^\]]+\]|\^\[[^\]]+\]',c.content):fail('unresolved_reference',parent)
                out.append(escape(c.content,quote=False))
            elif typ in ('softbreak','hardbreak'):out.append('\n' if typ=='softbreak' else '<br>')
            elif typ=='code_inline':out.extend(('<code>',escape(c.content,quote=False),'</code>'))
            elif typ in ('strong_open','em_open','s_open'):tag_open(c.tag)
            elif typ in ('strong_close','em_close','s_close'):tag_close(c.tag)
            elif typ=='link_open':
                counts['links']+=1
                if counts['links']>512 or set(c.attrs)!={'href'}:fail('link_attributes',parent)
                href=c.attrs['href'];attrs=''
                if href.startswith('#'):
                    if href[1:] not in anchors:fail('unresolved_reference',parent)
                elif _ReadingHtml._reading_href(href):pass
                elif _ReadingHtml._citation_href(href):attrs=' data-logos-citation="true"'
                else:fail('unsafe_link',parent)
                tag_open('a',f' href="{escape(href,quote=True)}"'+attrs)
            elif typ=='link_close':tag_close('a')
            elif typ=='footnote_ref':
                counts['footnote_refs']+=1;n=c.meta['id']+1
                if counts['footnote_refs']>512:fail('footnote_limit',parent)
                out.append(f'<sup><a href="#md-note-{n}">[{n}]</a></sup>')
            elif typ=='image':fail('image',parent)
            elif typ=='html_inline':fail('raw_html',parent)
            else:fail('unsupported_inline',parent)
    for i,t in enumerate(tokens):
        typ=t.type
        if typ=='inline':
            wrapper=inline_wrapper.get(i)
            if wrapper:tag_open('p',f' id="{wrapper}"')
            inline(t.children,t)
            if wrapper:tag_close('p')
        elif typ=='heading_open':counts['headings']+=1;tag_open(f'h{int(t.tag[1])+heading_shift}',f' id="{heading_ids[i]}"')
        elif typ=='heading_close':tag_close(f'h{int(t.tag[1])+heading_shift}')
        elif typ=='paragraph_open':
            counts['paragraphs']+=1;tag_open('p',f' id="{block_ids[i]}"' if i in block_ids else '')
        elif typ=='paragraph_close':tag_close('p')
        elif typ in ('bullet_list_open','ordered_list_open','list_item_open','blockquote_open','table_open','thead_open','tbody_open','tr_open','th_open','td_open'):
            if t.attrs:fail('unsupported_attributes',t)
            if typ in ('bullet_list_open','ordered_list_open'):counts['lists']+=1
            if typ=='blockquote_open':counts['quotes']+=1
            if typ=='table_open':counts['tables']+=1
            if typ in ('th_open','td_open'):
                counts['table_cells']+=1
                if counts['table_cells']>2048:fail('table_limit',t)
            tag_open(t.tag,' data-logos-block="table"' if typ=='table_open' else '')
        elif typ in ('bullet_list_close','ordered_list_close','list_item_close','blockquote_close','table_close','thead_close','tbody_close','tr_close','th_close','td_close'):tag_close(t.tag)
        elif typ in ('code_block','fence'):
            if t.info.strip():fail('fence_language',t)
            counts['code_blocks']+=1;out.extend(('<pre><code>',escape(t.content,quote=False),'</code></pre>'))
        elif typ=='footnote_block_open':tag_open('ol')
        elif typ=='footnote_open':tag_open('li',f' id="md-note-{t.meta["id"]+1}"')
        elif typ=='footnote_anchor':
            key=(t.meta['id'],t.meta.get('subId',0));target=foot_back.get(key)
            if not target:fail('unresolved_reference',t)
            out.append(f' <a href="#{target}">↩</a>')
        elif typ=='footnote_close':tag_close('li')
        elif typ=='footnote_block_close':tag_close('ol')
        elif typ=='html_block':fail('raw_html',t)
        else:fail('unsupported_block',t)
    if stack or sum(t.type=='footnote_anchor' for t in tokens)!=counts['footnote_refs'] or sum(t.type=='footnote_open' for t in tokens)!=counts['footnotes']:fail('structure')
    html=''.join(out)
    if not html.strip() or len(html.encode())>MAX_BYTES:fail('converted_size')
    try:canonical=_ImportSource(html)
    except ValueError:fail('canonical')
    if canonical.images:fail('image')
    return html,{'parser':PARSER,'policy_version':POLICY,'sha256':sha256(html.encode()).hexdigest(),'counts':counts,'heading_shift':heading_shift}
