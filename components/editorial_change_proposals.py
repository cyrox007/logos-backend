"""Private manual proposals; existing immutable draft history and CAS remain authoritative."""
import json
from hashlib import sha256
from uuid import UUID
from sqlalchemy import table,column,Uuid,Integer,DateTime,String,select,insert,update,func
from components.editorial_drafts import (_read,read_draft_revision,save_draft,_draft_title,_draft_content,
    _draft_image_ids,_validate_draft_images,_creation_uid,DraftConflict)
from components.editorial_note_transfer import CanonicalDraft
from components.editorial_research import _uid,ResearchConflict,ResearchNotFound

PROPOSALS=table('editorial_change_proposals',
    column('id',Uuid),column('publication_id',Uuid),column('owner_uid',Uuid),
    column('base_version',Integer),column('base_hash',String),column('proposed_title',String),
    column('proposed_content'),column('proposed_hash',String),column('request_hash',String),
    column('origin',String),column('state',String),column('accepted_version',Integer),
    column('decision_uid',Uuid),column('decision_hash',String),column('decided_at',DateTime(timezone=True)),
    column('created_at',DateTime(timezone=True)))
_PAGE=20
_OWNER_LIMIT=256
_TARGET_LIMIT=32


def digest(value):
    return sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()


def content_hash(title,content):
    return digest([title,content])


def _find(db,owner,pub,uid,*,lock=False):
    q=select(PROPOSALS).where(PROPOSALS.c.id==_uid(uid),PROPOSALS.c.owner_uid==owner,PROPOSALS.c.publication_id==pub)
    if lock:q=q.with_for_update()
    row=db.execute(q).mappings().one_or_none()
    if row is None:raise ResearchNotFound()
    return row


def _state(row,current):
    return 'conflict' if row['state']=='pending' and current.version!=row['base_version'] else row['state']


def _summary(row,current):
    return {'id':str(row['id']),'publication_id':str(row['publication_id']),
            'base_version':row['base_version'],'base_hash':row['base_hash'],'proposed_hash':row['proposed_hash'],
            'title':row['proposed_title'],'origin':row['origin'],'state':_state(row,current),
            'accepted_version':row['accepted_version'],'decision_uid':str(row['decision_uid']) if row['decision_uid'] else None,
            'created_at':row['created_at'].isoformat()}


def _draft_view(current):
    return {'publication_id':str(current.publication_id),'version':current.version,'title':current.title,
            'content':current.content,'status':current.status,'state_version':current.state_version,
            'published_version':current.published_version,'category_id':str(current.category_id) if current.category_id else None,
            'metadata':current.metadata,**({'cover_asset_id':str(current.cover_asset_id)} if current.cover_asset_id else {})}


def _detail(db,row,current):
    original=read_draft_revision(db,current.publication_id,row['base_version'])
    if content_hash(original['title'],original['content'])!=row['base_hash']:raise ResearchConflict()
    return {**_summary(row,current),'base':{'version':original['version'],'title':original['title'],'content':original['content']},
            'current':_draft_view(current),'proposed':{'title':row['proposed_title'],'content':row['proposed_content']}}


def listing(db,owner,pub,params):
    if set(params)-{'before'}:raise ValueError()
    current=_read(db,pub,lock=False)
    q=select(PROPOSALS).where(PROPOSALS.c.owner_uid==owner,PROPOSALS.c.publication_id==pub)
    if 'before' in params:q=q.where(PROPOSALS.c.id>_uid(params['before']))
    rows=db.execute(q.order_by(PROPOSALS.c.id).limit(_PAGE+1)).mappings().all()
    return {'items':[_summary(row,current) for row in rows[:_PAGE]],
            'before':str(rows[_PAGE-1]['id']) if len(rows)>_PAGE else None}


def detail(db,owner,pub,uid):
    current=_read(db,pub,lock=False)
    return _detail(db,_find(db,owner,pub,uid),current)


def _canonical(db,content,base):
    content=_draft_content(content)
    CanonicalDraft(content)
    # M10 text proposals cannot introduce a new media asset. Existing exact
    # images can remain or be removed; use the existing editor for new media.
    if not _draft_image_ids(content)<=_draft_image_ids(base):raise ValueError()
    _validate_draft_images(db,content)
    return content


def create(db,owner,pub,payload):
    if not isinstance(payload,dict) or set(payload)!={'uid','base_version','base_hash','title','content'}:raise ValueError()
    uid=_creation_uid(payload['uid']);version=payload['base_version']
    if type(version) is not int or version<1:raise ValueError()
    h=digest(payload);current=_read(db,pub,lock=True)
    old=db.execute(select(PROPOSALS).where(PROPOSALS.c.id==uid)).mappings().one_or_none()
    if old:
        if old['owner_uid']!=owner or old['publication_id']!=pub or old['request_hash']!=h:raise ResearchConflict()
        return _detail(db,old,current)
    if current.status=='archived':raise ResearchConflict()
    base=read_draft_revision(db,pub,version)
    if payload['base_hash']!=content_hash(base['title'],base['content']):raise ResearchConflict()
    title=_draft_title(payload['title']);content=_canonical(db,payload['content'],base['content'])
    if title==base['title'] and content==base['content']:raise ValueError()
    if db.scalar(select(func.count()).select_from(PROPOSALS).where(PROPOSALS.c.owner_uid==owner))>=_OWNER_LIMIT:raise ValueError()
    if db.scalar(select(func.count()).select_from(PROPOSALS).where(PROPOSALS.c.owner_uid==owner,PROPOSALS.c.publication_id==pub))>=_TARGET_LIMIT:raise ValueError()
    row=db.execute(insert(PROPOSALS).values(id=uid,owner_uid=owner,publication_id=pub,base_version=version,
        base_hash=payload['base_hash'],proposed_title=title,proposed_content=content,proposed_hash=content_hash(title,content),request_hash=h).returning(*PROPOSALS.c)).mappings().one()
    return _detail(db,row,current)


def decision(db,owner,pub,uid,payload):
    if not isinstance(payload,dict) or set(payload)!={'uid','action','expected_version','expected_state_version'}:raise ValueError()
    action=payload['action'];expected=payload['expected_version'];state=payload['expected_state_version']
    decision_uid=_creation_uid(payload['uid'])
    if action not in ('accept','reject') or type(expected) is not int or expected<1 or type(state) is not int or state<0:raise ValueError()
    h=digest(payload);current=_read(db,pub,lock=True);row=_find(db,owner,pub,uid,lock=True)
    if row['state']!='pending':
        if row['decision_uid']!=decision_uid or row['decision_hash']!=h:raise ResearchConflict()
        return _detail(db,row,current)
    if db.scalar(select(PROPOSALS.c.id).where(PROPOSALS.c.decision_uid==decision_uid)) is not None:raise ResearchConflict()
    if current.version!=expected or current.state_version!=state:raise DraftConflict(current.version)
    accepted=None
    if action=='accept':
        if current.status=='archived' or current.version!=row['base_version']:raise DraftConflict(current.version)
        if content_hash(current.title,current.content)!=row['base_hash']:raise ResearchConflict()
        content=_canonical(db,row['proposed_content'],current.content)
        saved=save_draft(db,pub,expected_version=expected,editor_uid=owner,title=row['proposed_title'],content=content)
        if saved.version!=expected+1:raise ResearchConflict()
        accepted=saved.version;current=saved
    row=db.execute(update(PROPOSALS).where(PROPOSALS.c.id==row['id']).values(state='accepted' if accepted else 'rejected',
        accepted_version=accepted,decision_uid=decision_uid,decision_hash=h,decided_at=func.clock_timestamp()).returning(*PROPOSALS.c)).mappings().one()
    return _detail(db,row,current)
