"""Owner-scoped source identities, exact evidence revisions and bounded private attachments."""
import json
from hashlib import sha256
from datetime import date
from sqlalchemy import (DateTime,Integer,Uuid,column,table,select,insert,update,func,or_,text)
from sqlalchemy.dialects.postgresql import JSONB, insert as pg_insert
from components.editorial_metadata import SOURCES,SOURCE_FIELDS,plain,safe_url
from components.editorial_research import ResearchConflict,ResearchNotFound,_uid,_current
from components.editorial_notes import _get as get_note
from components.editorial_drafts import _creation_uid
from components.editorial_media import (_MEDIA,_metadata,_item,MAX_IMAGE_BYTES,_ALLOWED,
    prepare_editor_image,media_reference_guard,MediaLibraryFull)

KINDS=('scripture','patristic','church_document','scholarship','literature','film','series','anime','manga','game','localization','web','author_material','other')
RIGHTS=('unknown','private','permission','public_domain','licensed')
MODES=('quote','paraphrase','observation')
VERIFICATIONS=('unknown','pending','verified','disputed','rejected')
DETAILS=table('research_source_details',column('source_id',Uuid),column('kind'),column('provenance'),column('rights'),column('access_note'),column('creation_hash'))
SOURCE_REVS=table('research_source_revisions',column('source_id',Uuid),column('version',Integer),column('actor_uid',Uuid),column('snapshot',JSONB),column('created_at',DateTime(timezone=True)))
USES=table('research_source_uses',column('id',Uuid),column('research_id',Uuid),column('source_id',Uuid),column('source_version',Integer),column('source_snapshot',JSONB),column('note_id',Uuid),column('locator',JSONB),column('mode'),column('verification'),column('verification_note'),column('version',Integer),column('creation_hash'))
USE_REVS=table('research_source_use_revisions',column('use_id',Uuid),column('version',Integer),column('actor_uid',Uuid),column('snapshot',JSONB),column('created_at',DateTime(timezone=True)))
ATTACH=table('research_media_attachments',column('asset_id',Uuid),column('research_id',Uuid),column('note_id',Uuid),column('source_id',Uuid),column('raw_sha'),column('created_at',DateTime(timezone=True)))
PRIVATE_TOTAL=32*1024*1024
PRIVATE_OWNER=16*1024*1024
PAGE=30
SOURCE_INPUT={'description','url','archive_reference','work_title','edition','kind','provenance','rights','access_note'}
USE_INPUT={'locator','mode','verification','verification_note','note_id'}


def digest(payload):
    return sha256(json.dumps(payload,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()


def bounded(value,limit):
    value=plain(value,limit)
    if len(value.encode())>limit:raise ValueError()
    return value


def _source_values(payload):
    if not isinstance(payload,dict) or set(payload)!=SOURCE_INPUT:raise ValueError()
    if payload['kind'] not in KINDS or payload['rights'] not in RIGHTS:raise ValueError()
    s={'description':plain(payload['description'],1000,required=True),'url':safe_url(payload['url']),
        'archive_reference':plain(payload['archive_reference'],1000),'work_title':plain(payload['work_title'],500),
        'edition':plain(payload['edition'],1000)}
    d={'kind':payload['kind'],'rights':payload['rights'],'provenance':bounded(payload['provenance'],8192),'access_note':bounded(payload['access_note'],8192)}
    return s,d


def _source(db,owner,raw,*,lock=False,private=False):
    s=SOURCES.c;d=DETAILS.c
    condition=(s.scope=='research_private') & (s.owner_uid==owner)
    q=select(*[s[k] for k in SOURCE_FIELDS],s.scope,d.kind,d.provenance,d.rights,d.access_note,d.creation_hash).select_from(SOURCES.outerjoin(DETAILS,d.source_id==s.id)).where(s.id==_uid(raw),condition if private else or_(s.scope=='shared',condition))
    if lock:q=q.with_for_update(of=SOURCES)
    row=db.execute(q).mappings().one_or_none()
    if not row:raise ResearchNotFound()
    return row


def _source_out(row):
    return {k:str(row[k]) if k in ('id','author_id') and row[k] is not None else row[k] for k in set(SOURCE_FIELDS)|{'scope','kind','rights','provenance','access_note'}}


def read_source(db,owner,raw):
    return _source_out(_source(db,owner,raw))


def list_sources(db,owner,params):
    if set(params)-{'before'}:raise ValueError()
    s=SOURCES.c
    q=select(s.id,s.description,s.scope,s.version).where(or_(s.scope=='shared',(s.scope=='research_private') & (s.owner_uid==owner)))
    if 'before' in params:q=q.where(s.id>_uid(params['before']))
    rows=db.execute(q.order_by(s.id).limit(PAGE+1)).mappings().all()
    return {'items':[{**dict(r),'id':str(r['id'])} for r in rows[:PAGE]],'before':str(rows[PAGE-1]['id']) if len(rows)>PAGE else None}


def _record_source(db,owner,uid):
    out=read_source(db,owner,str(uid))
    db.execute(insert(SOURCE_REVS).values(source_id=uid,version=out['version'],actor_uid=owner,snapshot=out))
    return out


def create_source(db,owner,payload):
    if not isinstance(payload,dict) or set(payload)!=SOURCE_INPUT|{'uid'}:raise ValueError()
    uid=_creation_uid(payload['uid']);s,d=_source_values({k:payload[k] for k in SOURCE_INPUT});h=digest(payload)
    row=db.scalar(pg_insert(SOURCES).values(id=uid,scope='research_private',owner_uid=owner,version=1,**s).on_conflict_do_nothing(index_elements=[SOURCES.c.id]).returning(SOURCES.c.id))
    if row:
        db.execute(insert(DETAILS).values(source_id=uid,creation_hash=h,**d))
        return _record_source(db,owner,uid),True
    try:old=_source(db,owner,str(uid),private=True)
    except ResearchNotFound:raise ResearchConflict() from None
    if old['creation_hash']!=h:raise ResearchConflict()
    # Creation replay returns original revision, not a later edit.
    return db.scalar(select(SOURCE_REVS.c.snapshot).where(SOURCE_REVS.c.source_id==uid,SOURCE_REVS.c.version==1)),False


def change_source(db,owner,raw,payload):
    if not isinstance(payload,dict) or set(payload)!=SOURCE_INPUT|{'expected_version'}:raise ValueError()
    current=_source(db,owner,raw,lock=True,private=True);v=payload['expected_version']
    if type(v) is not int or v!=current['version'] or v>=2147483647:raise ResearchConflict()
    s,d=_source_values({k:payload[k] for k in SOURCE_INPUT})
    if all(current[k]==value for k,value in (s|d).items()):return _source_out(current)
    uid=current['id'];db.execute(update(SOURCES).where(SOURCES.c.id==uid).values(version=v+1,**s))
    db.execute(update(DETAILS).where(DETAILS.c.source_id==uid).values(**d))
    return _record_source(db,owner,uid)


def source_revision(db,owner,raw,version):
    current=_source(db,owner,raw,private=True)
    row=db.scalar(select(SOURCE_REVS.c.snapshot).where(SOURCE_REVS.c.source_id==current['id'],SOURCE_REVS.c.version==version))
    if row is None:raise ResearchNotFound()
    return row


# Explicit finite locator schemas. Unknown field or incompatible kind is invalid.
LOCATORS={'scripture':({'book','chapter','verse_start','verse_end','translation'},{'book','chapter'}),
          'page':({'volume','page','paragraph','section'},{'page'}),
          'episode':({'season','episode','timecode'},{'episode'}),
          'manga':({'chapter','page'},{'chapter'}),
          'game':({'quest','dialogue','string_id','localization','branch','language','edition'},set()),
          'web':({'url','accessed_on'},{'url'}),
          'other':({'detail'},{'detail'})}


def _locator(value):
    if not isinstance(value,dict) or 'type' not in value or value['type'] not in LOCATORS:raise ValueError()
    kind=value['type'];allowed,required=LOCATORS[kind];keys=set(value)-{'type'}
    if not required<=keys<=allowed or not keys:raise ValueError()
    result={'type':kind}
    for k in keys:
        v=value[k]
        if k in ('chapter','verse_start','verse_end','season','episode') and kind!='manga':
            if type(v) is not int or not 1<=v<=10000:raise ValueError()
        elif k=='url':
            v=safe_url(v)
            if not v:raise ValueError()
        elif k=='accessed_on':
            if not isinstance(v,str) or len(v)!=10 or date.fromisoformat(v).isoformat()!=v:raise ValueError()
        else:v=plain(v,500,required=True)
        result[k]=v
    if kind=='scripture':
        from components.editorial_reading_context import BOOKS
        if result['book'] not in BOOKS or result['chapter']>BOOKS[result['book']]:raise ValueError()
        start,end=result.get('verse_start'),result.get('verse_end')
        if (start is None)!=(end is None) or (start is not None and not 1<=start<=end<=176):raise ValueError()
    if kind=='episode' and 'timecode' in result:
        import re
        if not re.fullmatch(r'(?:[0-9]{1,3}:)?[0-5][0-9]:[0-5][0-9]',result['timecode']):raise ValueError()
    return result


LOCATOR_BY_KIND={'scripture':{'scripture','page','other'},'patristic':{'page','other'},'church_document':{'page','web','other'},'scholarship':{'page','web','other'},'literature':{'page','other'},'film':{'episode','other'},'series':{'episode','other'},'anime':{'episode','other'},'manga':{'manga','other'},'game':{'game','other'},'localization':{'game','other'},'web':{'web','other'}}

def _use_values(db,owner,payload,source_kind):
    if not isinstance(payload,dict) or set(payload)!=USE_INPUT:raise ValueError()
    if payload['mode'] not in MODES or payload['verification'] not in VERIFICATIONS:raise ValueError()
    detail=bounded(payload['verification_note'],8192)
    if payload['verification'] in ('verified','disputed','rejected') and not detail:raise ValueError()
    note=payload['note_id']
    if note is not None:
        row=get_note(db,owner,note)
        if row['status']=='trashed':raise ResearchNotFound()
        note=row['id']
    locator=_locator(payload['locator'])
    if source_kind in LOCATOR_BY_KIND and locator['type'] not in LOCATOR_BY_KIND[source_kind]:raise ValueError()
    return {'locator':locator,'mode':payload['mode'],'verification':payload['verification'],'verification_note':detail,'note_id':note}


def _use(db,owner,research_id,uid,*,lock=False):
    research=_current(db,owner,research_id,lock=lock)
    if lock and research['status']=='archived':raise ResearchConflict()
    q=select(USES).where(USES.c.research_id==research['id'],USES.c.id==_uid(uid))
    if lock:q=q.with_for_update()
    row=db.execute(q).mappings().one_or_none()
    if not row:raise ResearchNotFound()
    return row


def _use_out(row):
    return {k:str(v) if k in ('id','research_id','source_id','note_id') and v is not None else v for k,v in row.items() if k!='creation_hash'}


def _record_use(db,owner,row):
    out=_use_out(row);db.execute(insert(USE_REVS).values(use_id=row['id'],version=row['version'],actor_uid=owner,snapshot=out));return out


def list_uses(db,owner,research_id,params):
    if set(params)-{'before'}:raise ValueError()
    parent=_current(db,owner,research_id)
    q=select(USES).where(USES.c.research_id==parent['id'])
    if 'before' in params:q=q.where(USES.c.id>_uid(params['before']))
    rows=db.execute(q.order_by(USES.c.id).limit(PAGE+1)).mappings().all()
    return {'items':[_use_out(r) for r in rows[:PAGE]],'before':str(rows[PAGE-1]['id']) if len(rows)>PAGE else None}


def create_use(db,owner,research_id,payload):
    if not isinstance(payload,dict) or set(payload)!=USE_INPUT|{'uid','source_id','source_version'}:raise ValueError()
    parent=_current(db,owner,research_id,lock=True)
    if parent['status']=='archived':raise ResearchConflict()
    uid=_creation_uid(payload['uid']);h=digest(payload)
    old=db.execute(select(USES).where(USES.c.id==uid,USES.c.research_id==parent['id'])).mappings().one_or_none()
    if old:
        if old['creation_hash']!=h:raise ResearchConflict()
        return db.scalar(select(USE_REVS.c.snapshot).where(USE_REVS.c.use_id==uid,USE_REVS.c.version==1)),False
    if db.scalar(select(func.count()).select_from(USES).where(USES.c.research_id==parent['id']))>=100:raise ValueError()
    source=_source(db,owner,payload['source_id'],lock=True);version=payload['source_version']
    if type(version) is not int or version!=source['version']:raise ResearchConflict()
    values=_use_values(db,owner,{k:payload[k] for k in USE_INPUT},source['kind'])
    row=db.execute(pg_insert(USES).values(id=uid,research_id=parent['id'],source_id=source['id'],source_version=version,source_snapshot=_source_out(source),creation_hash=h,version=1,**values).on_conflict_do_nothing(index_elements=[USES.c.id]).returning(*USES.c)).mappings().one_or_none()
    if not row:raise ResearchConflict()
    return _record_use(db,owner,row),True


def change_use(db,owner,research_id,uid,payload):
    if not isinstance(payload,dict) or set(payload)!=USE_INPUT|{'expected_version'}:raise ValueError()
    row=_use(db,owner,research_id,uid,lock=True);v=payload['expected_version']
    if type(v) is not int or v!=row['version'] or v>=2147483647:raise ResearchConflict()
    values=_use_values(db,owner,{k:payload[k] for k in USE_INPUT},row['source_snapshot'].get('kind'))
    if all(row[k]==value for k,value in values.items()):return _use_out(row)
    next_row=db.execute(update(USES).where(USES.c.id==row['id']).values(version=v+1,**values).returning(*USES.c)).mappings().one()
    return _record_use(db,owner,next_row)


def use_revision(db,owner,research_id,uid,version):
    row=_use(db,owner,research_id,uid)
    result=db.scalar(select(USE_REVS.c.snapshot).where(USE_REVS.c.use_id==row['id'],USE_REVS.c.version==version))
    if result is None:raise ResearchNotFound()
    return result


def _parent(db,owner,kind,raw,write=False):
    if kind=='research':
        row=_current(db,owner,raw,lock=write)
        if write and row['status']=='archived':raise ResearchConflict()
    elif kind=='note':
        row=get_note(db,owner,raw,lock=write)
        if write and row['status']!='active':raise ResearchConflict()
    elif kind=='source':row=_source(db,owner,raw,lock=write,private=True)
    else:raise ValueError()
    return row['id']


def _attachment(db,owner,kind,raw,uid):
    parent=_parent(db,owner,kind,raw);m=_MEDIA.c;a=ATTACH.c
    row=db.execute(select(m.id,m.original_name,m.mime_type,m.size_bytes,m.sha256,m.private_image,a.raw_sha).select_from(_MEDIA.join(ATTACH,a.asset_id==m.id)).where(m.id==_uid(uid),m.scope=='research_private',m.owner_uid==owner,a[kind+'_id']==parent)).mappings().one_or_none()
    if row is None:raise ResearchNotFound()
    return row


def list_attachments(db,owner,kind,raw):
    parent=_parent(db,owner,kind,raw);m=_MEDIA.c;a=ATTACH.c
    rows=db.execute(select(*_metadata(),m.sha256).select_from(_MEDIA.join(ATTACH,a.asset_id==m.id)).where(m.scope=='research_private',m.owner_uid==owner,a[kind+'_id']==parent).order_by(m.created_at,m.id).limit(49)).all()
    return {'items':[{**_item(row),'sha256':row.sha256} for row in rows]}


def upload(db,owner,kind,raw,uid,raw_bytes,mime,filename):
    parent=_parent(db,owner,kind,raw,write=True);asset_id=_creation_uid(uid)
    media_reference_guard(db)
    h=sha256(raw_bytes).hexdigest();name,ext,mime,data=prepare_editor_image(raw_bytes,mime,filename)
    m=_MEDIA.c;a=ATTACH.c
    row=db.execute(select(m.id,m.owner_uid,m.scope,m.original_name,m.mime_type,m.size_bytes,m.sha256,a.raw_sha,a[kind+'_id'].label('parent')).select_from(_MEDIA.outerjoin(ATTACH,a.asset_id==m.id)).where(m.id==asset_id)).mappings().one_or_none()
    if row:
        if row['owner_uid']!=owner or row['scope']!='research_private' or row['parent']!=parent or row['raw_sha']!=h or row['original_name']!=name or row['mime_type']!=mime:raise ResearchConflict()
        return {'id':str(asset_id),'name':name,'mime_type':mime,'size_bytes':row['size_bytes'],'sha256':row['sha256']}
    total=db.scalar(select(func.coalesce(func.sum(m.size_bytes),0)).where(m.scope=='research_private'))
    own=db.scalar(select(func.coalesce(func.sum(m.size_bytes),0)).where(m.scope=='research_private',m.owner_uid==owner))
    count=db.scalar(select(func.count()).select_from(ATTACH).where(a[kind+'_id']==parent))
    if total+len(data)>PRIVATE_TOTAL or own+len(data)>PRIVATE_OWNER or count>=48:raise MediaLibraryFull()
    checksum=sha256(data).hexdigest()
    db.execute(insert(_MEDIA).values(id=asset_id,storage_key=f"research/private/{asset_id}",original_name=name,extension=ext,mime_type=mime,size_bytes=len(data),sha256=checksum,is_public=False,private_image=data,scope='research_private',owner_uid=owner))
    db.execute(insert(ATTACH).values(asset_id=asset_id,raw_sha=h,**{kind+'_id':parent}))
    return {'id':str(asset_id),'name':name,'mime_type':mime,'size_bytes':len(data),'sha256':checksum}


def download(db,owner,kind,raw,uid):
    row=_attachment(db,owner,kind,raw,uid);data=bytes(row['private_image'])
    if not 1<=len(data)<=MAX_IMAGE_BYTES or len(data)!=row['size_bytes'] or sha256(data).hexdigest()!=row['sha256'] or row['mime_type'] not in _ALLOWED:raise ResearchNotFound()
    return row['original_name'],data
