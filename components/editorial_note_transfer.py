"""Explicit, private, version-pinned note fragment transfer into the existing draft.

No copied note metadata in article or public snapshot. The receipt contains only private provenance.
"""
import json
from hashlib import sha256
from html import escape
from html.parser import HTMLParser
from uuid import UUID
from sqlalchemy import table, column, Uuid, Integer, String, select, insert
from components.editorial_drafts import _read, save_draft, DraftConflict, _creation_uid
from components.editorial_article_import import _ImportSource
from components.editorial_notes import _get, revision
from components.editorial_research import _uid, ResearchConflict, ResearchNotFound

EVENTS=table('note_transfer_events',column('id',Uuid),column('publication_id',Uuid),
    column('base_version',Integer),column('base_state_version',Integer),column('new_version',Integer),column('actor_uid',Uuid),
    column('note_id',Uuid),column('note_version',Integer),column('start_offset',Integer),
    column('end_offset',Integer),column('insert_offset',Integer),column('fragment_sha256',String),
    column('request_hash',String))
_BLOCK={'p','h2','h3','h4','h5','h6','li','blockquote','td','th','figcaption','pre'}
_MAX_FRAGMENT=16384


class NoteTransferStateConflict(Exception):
    def __init__(self,current):
        self.current_version=current.version
        self.current_state_version=current.state_version
        self.status=current.status



class NoteText(HTMLParser):
    def __init__(self, value):
        super().__init__(convert_charrefs=True)
        self.parts=[]
        self.feed(value)
        self.close()

    def handle_data(self,data):
        self.parts.append(data)

    def handle_starttag(self,tag,attrs):
        if tag=='br':self.parts.append('\n')

    def handle_endtag(self,tag):
        if tag in _BLOCK:self.parts.append('\n')

    def handle_startendtag(self,tag,attrs):
        self.handle_starttag(tag,attrs)


class CanonicalDraft(_ImportSource):
    """Reuse the article's source policy, allowing only existing private image markup."""
    def __init__(self,source):
        self.boundaries=set()
        super().__init__(source)
        self.boundaries.add(len(source))

    def handle_starttag(self,tag,attrs):
        if tag=='img':
            values=dict(attrs)
            if (len(attrs)!=len(values) or set(values)!={'data-logos-editor-image','alt'}
                or not isinstance(values['alt'],str) or len(values['alt'])>300):
                raise ValueError()
            _uid(values['data-logos-editor-image'])
            return
        super().handle_starttag(tag,attrs)

    def handle_data(self,data):
        if not self.stack and data.strip():
            raise ValueError('Transfer requires a canonical HTML draft')

    def handle_endtag(self,tag):
        super().handle_endtag(tag)
        if not self.stack and tag=='p':
            # HTMLParser position is at opening '<' of the end tag; canonical
            # editor closing tags are literally </p>. Preserve original bytes.
            line,col=self.getpos();offset=self.offsets[line-1]+col
            if self.source[offset:offset+4]=='</p>':self.boundaries.add(offset+4)


def preview(db,owner,note_id,version,*,lock=False):
    if type(version) is not int or version<1:raise ValueError()
    note=_get(db,owner,note_id,lock=lock)
    if note['status']=='trashed':raise ResearchNotFound()
    row=revision(db,owner,note_id,version)
    value=row['content']
    if row['content_format']=='html':value=''.join(NoteText(value).parts)
    # Textarea line endings are LF; canonicalize only the visible projection, never the source.
    value=value.replace('\r\n','\n').replace('\r','\n')
    return {'note_id':row['id'],'version':row['version'],'text':value,'title':row['title']}


def _receipt(row):
    return {k:str(v) if isinstance(v,UUID) else v for k,v in row.items()
            if k not in ('actor_uid','request_hash')}


def _response(row,current):
    return {'receipt':_receipt(row),'current_version':current.version,'current_state_version':current.state_version,'current_status':current.status,
            'draft': {'publication_id':str(current.publication_id),'version':current.version,
                      'title':current.title,'content':current.content,
                      'published_version':current.published_version,'state_version':current.state_version,
                      'status':current.status,'category_id':str(current.category_id) if current.category_id else None,
                      'metadata':current.metadata,
                      **({'cover_asset_id':str(current.cover_asset_id)} if current.cover_asset_id else {})}
            if current.version==row['new_version'] and current.state_version==row['base_state_version'] else None}


def transfer(db,owner,publication_id,payload):
    names={'uid','expected_version','expected_state_version','note_id','note_version','start_offset','end_offset','insert_offset','fragment_sha256'}
    if not isinstance(payload,dict) or set(payload)!=names:raise ValueError()
    uid=_creation_uid(payload['uid']);note_id=_uid(payload['note_id'])
    version,state,start,end,offset=(payload[k] for k in ('expected_version','expected_state_version','start_offset','end_offset','insert_offset'))
    if any(type(n) is not int for n in (version,state,start,end,offset,payload['note_version'])) or not (version>0 and state>=0 and 0<=start<end and offset>=0):
        raise ValueError()
    if not isinstance(payload['fragment_sha256'],str) or len(payload['fragment_sha256'])!=64:raise ValueError()
    digest=sha256(json.dumps(payload,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()
    current=_read(db,publication_id,lock=True)
    old=db.execute(select(EVENTS).where(EVENTS.c.id==uid)).mappings().one_or_none()
    if old:
        if old['actor_uid']!=owner or old['publication_id']!=publication_id or old['request_hash']!=digest:raise ResearchConflict()
        return _response(old,current)
    if current.version!=version:raise DraftConflict(current.version)
    if current.state_version!=state or current.status=='archived':raise NoteTransferStateConflict(current)
    src=preview(db,owner,str(note_id),payload['note_version'],lock=True)
    if end>len(src['text']):raise ValueError()
    selected=src['text'][start:end]
    if not selected.strip() or len(selected.encode())>_MAX_FRAGMENT or sha256(selected.encode()).hexdigest()!=payload['fragment_sha256']:
        raise ValueError()
    parser=CanonicalDraft(current.content)
    if offset not in parser.boundaries:raise ValueError()
    paragraph='<p>'+escape(selected,quote=False).replace('\n','<br>')+'</p>'
    content=current.content[:offset]+paragraph+current.content[offset:]
    saved=save_draft(db,publication_id,expected_version=version,editor_uid=owner,
                     title=current.title,content=content)
    if saved.version!=version+1:raise ResearchConflict()
    row=db.execute(insert(EVENTS).values(id=uid,publication_id=publication_id,base_version=version,base_state_version=state,
        new_version=saved.version,actor_uid=owner,note_id=note_id,note_version=payload['note_version'],
        start_offset=start,end_offset=end,insert_offset=offset,fragment_sha256=payload['fragment_sha256'],
        request_hash=digest).returning(*EVENTS.c)).mappings().one()
    return _response(row,saved)
