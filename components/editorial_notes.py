"""Private notes, immutable initial capture, plain or canonical non-media HTML."""
from datetime import datetime, timezone
from hashlib import sha256
import json
from uuid import UUID
from sqlalchemy import DateTime,Integer,Uuid,column,table,select,insert,update,func,tuple_
from sqlalchemy.dialects.postgresql import JSONB, insert as pg_insert
from components.editorial_drafts import _creation_uid
from components.editorial_article_import import _ImportSource
from components.editorial_research import ResearchConflict,ResearchNotFound,_uid,PAGE

PROVENANCE=('author','dictation','quotation','paraphrase','editor_suggestion','ai_suggestion','unknown')
FORMATS=('text','html')
STATES=('active','archived','trashed')
FIELDS={'title','content','content_format','provenance_kind','provenance_detail','observed_at'}
NOTES=table('author_notes',column('id',Uuid),column('owner_uid',Uuid),column('title'),column('content'),
            column('content_format'),column('provenance_kind'),column('provenance_detail'),column('observed_at',DateTime(timezone=True)),
            column('status'),column('previous_status'),column('version',Integer),column('creation_hash'),
            column('created_at',DateTime(timezone=True)),column('updated_at',DateTime(timezone=True)))
REVISIONS=table('author_note_revisions',column('note_id',Uuid),column('version',Integer),column('actor_uid',Uuid),
                column('snapshot',JSONB),column('operation'),column('created_at',DateTime(timezone=True)))


def _time(value):
    if value is None:return None
    if not isinstance(value,str) or len(value)>40:raise ValueError()
    stamp=datetime.fromisoformat(value)
    if stamp.tzinfo is None:raise ValueError()
    return stamp.astimezone(timezone.utc)


def _check(payload):
    if not isinstance(payload,dict) or set(payload)!=FIELDS:raise ValueError()
    values=dict(payload)
    for key,limit in [('title',255),('content',131072),('provenance_detail',8000)]:
        value=values[key]
        if not isinstance(value,str) or '\0' in value or any(0xD800<=ord(c)<=0xDFFF for c in value) or len(value)>limit:raise ValueError()
    content=values['content']
    if not content.strip() or len(content.encode())>131072 or values['content_format'] not in FORMATS:raise ValueError()
    if values['provenance_kind'] is not None and values['provenance_kind'] not in PROVENANCE:raise ValueError()
    values['observed_at']=_time(values['observed_at'])
    if values['content_format']=='html':
        # Reuse the strict article import parser; notes cannot refer to staged
        # or existing article media. No image transport until scoped media ACL.
        parser=_ImportSource(content)
        if parser.images:raise ValueError()
    return values


def _out(row):
    return {k:str(row[k]) if isinstance(row[k],UUID) else row[k].astimezone(timezone.utc).isoformat() if isinstance(row[k],datetime) else row[k]
            for k in FIELDS|{'id','status','previous_status','version','created_at','updated_at'}}


def _get(db,owner,raw,lock=False):
    query=select(NOTES).where(NOTES.c.owner_uid==owner,NOTES.c.id==_uid(raw))
    if lock:query=query.with_for_update()
    row=db.execute(query).mappings().one_or_none()
    if row is None:raise ResearchNotFound()
    return row


def _record(db,owner,row,operation):
    snapshot=_out(row)
    db.execute(insert(REVISIONS).values(note_id=row['id'],version=row['version'],actor_uid=owner,snapshot=snapshot,operation=operation))
    return snapshot


def create(db,owner,payload):
    if not isinstance(payload,dict) or set(payload)!=FIELDS|{'uid'}:raise ValueError()
    uid=_creation_uid(payload['uid']);values=_check({k:payload[k] for k in FIELDS})
    digest=sha256(json.dumps(payload,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()
    row=db.execute(pg_insert(NOTES).values(id=uid,owner_uid=owner,version=1,status='active',creation_hash=digest,**values)
                   .on_conflict_do_nothing(index_elements=[NOTES.c.id]).returning(*NOTES.c)).mappings().one_or_none()
    if row is not None:return _record(db,owner,row,'create'),True
    try:row=_get(db,owner,str(uid))
    except ResearchNotFound:raise ResearchConflict() from None
    if row['creation_hash']!=digest:raise ResearchConflict()
    return _out(row),False


def read(db,owner,raw):return _out(_get(db,owner,raw))


def change(db,owner,raw,payload):
    if not isinstance(payload,dict) or type(payload.get('expected_version')) is not int:raise ValueError()
    row=_get(db,owner,raw,True);operation=payload.get('operation');state=row['status']
    if row['version']!=payload['expected_version']:raise ResearchConflict()
    if operation=='revise' and set(payload)=={'operation','expected_version','fields'}:
        if state!='active':raise ResearchConflict()
        values=_check(payload['fields'])
        if values['content_format']!=row['content_format']:raise ValueError()
    elif set(payload)=={'operation','expected_version'}:
        if operation=='archive' and state=='active':values={'status':'archived','previous_status':'active'}
        elif operation=='trash' and state in ('active','archived'):values={'status':'trashed','previous_status':state}
        elif operation=='restore' and state in ('archived','trashed'):
            previous=row['previous_status'];values={'status':previous,'previous_status':'active' if previous=='archived' else None}
        else:raise ResearchConflict()
    else:raise ValueError()
    if all(row[k]==v for k,v in values.items()):return _out(row)
    result=db.execute(update(NOTES).where(NOTES.c.id==row['id'],NOTES.c.owner_uid==owner).values(**values,version=row['version']+1,updated_at=func.clock_timestamp())
                      .returning(*NOTES.c)).mappings().one()
    return _record(db,owner,result,operation)


def list_notes(db,owner,params):
    if set(params)-{'status','before'}:raise ValueError()
    query=select(NOTES.c.id,NOTES.c.title,NOTES.c.content_format,NOTES.c.provenance_kind,NOTES.c.status,NOTES.c.version,NOTES.c.updated_at).where(NOTES.c.owner_uid==owner)
    state=params.get('status','active')
    if state not in STATES:raise ValueError()
    query=query.where(NOTES.c.status==state)
    if 'before' in params:
        before=params['before'];stamp,sep,identifier=before.partition('|')
        if not sep or len(before)>80:raise ValueError()
        date=_time(stamp)
        if date is None:raise ValueError()
        query=query.where(tuple_(NOTES.c.updated_at,NOTES.c.id)<(date,_uid(identifier)))
    rows=db.execute(query.order_by(NOTES.c.updated_at.desc(),NOTES.c.id.desc()).limit(PAGE+1)).mappings().all()
    items=[{**dict(row),'id':str(row['id']),'updated_at':row['updated_at'].astimezone(timezone.utc).isoformat()} for row in rows[:PAGE]]
    return {'items':items,'before':items[-1]['updated_at']+'|'+items[-1]['id'] if len(rows)>PAGE else None}


def history(db,owner,raw,params):
    if set(params)-{'before'}:raise ValueError()
    row=_get(db,owner,raw);q=select(REVISIONS.c.version,REVISIONS.c.operation,REVISIONS.c.created_at).where(REVISIONS.c.note_id==row['id'])
    if 'before' in params:
        b=params['before']
        if not b.isascii() or not b.isdecimal() or len(b)>9 or int(b)<1:raise ValueError()
        q=q.where(REVISIONS.c.version<int(b))
    rows=db.execute(q.order_by(REVISIONS.c.version.desc()).limit(PAGE+1)).mappings().all()
    return {'items':[{**dict(r),'created_at':r['created_at'].astimezone(timezone.utc).isoformat()} for r in rows[:PAGE]],'before':str(rows[PAGE-1]['version']) if len(rows)>PAGE else None}


def revision(db,owner,raw,version):
    row=_get(db,owner,raw);result=db.execute(select(REVISIONS.c.snapshot).where(REVISIONS.c.note_id==row['id'],REVISIONS.c.version==version)).scalar_one_or_none()
    if result is None:raise ResearchNotFound()
    return result
