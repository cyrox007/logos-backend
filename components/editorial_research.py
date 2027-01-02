"""Private research registry: separate from publication/content services."""
from hashlib import sha256
from datetime import datetime
import json
from uuid import UUID

from sqlalchemy import (DateTime, Integer, SmallInteger, Uuid, column, table, select, insert,
                        update, func, tuple_, case)
from sqlalchemy.dialects.postgresql import JSONB, insert as pg_insert
from components.editorial_drafts import _creation_uid
from components.editorial_metadata import PUBLICATION_TYPES

STATES = ('idea','collecting','researching','structuring','writing','proofreading',
          'source_checking','completed','deferred','archived')
TEXT_LIMITS = {'title':255,'initial_intent':8000,'subject':2000,'motivation':8000,
               'overview':16000,'next_action':4000,'readiness':4000}
FIELDS = set(TEXT_LIMITS) | {'type_id','priority','status'}
EDIT_FIELDS = FIELDS - {'initial_intent'}
PAGE = 30
RESEARCH = table('researches',column('id',Uuid),column('owner_uid',Uuid),column('type_id',Uuid),
                 *(column(key) for key in TEXT_LIMITS),column('priority',SmallInteger),column('status'),
                 column('previous_status'),column('version',Integer),column('creation_hash'),
                 column('created_at',DateTime(timezone=True)),column('updated_at',DateTime(timezone=True)))
REVISIONS = table('research_revisions',column('research_id',Uuid),column('version',Integer),
                  column('actor_uid',Uuid),column('snapshot',JSONB),column('operation'),
                  column('created_at',DateTime(timezone=True)))

class ResearchConflict(Exception):
    pass

class ResearchNotFound(Exception):
    pass

class ResearchActorMismatch(Exception):
    pass


def _uid(raw):
    if not isinstance(raw,str) or len(raw)!=36 or str(UUID(raw))!=raw:
        raise ValueError('Некорректный идентификатор')
    return UUID(raw)


def _payload(row):
    return {key: (str(row[key]) if isinstance(row[key], UUID) else row[key].isoformat()
                  if isinstance(row[key],datetime) else row[key])
            for key in FIELDS | {'id','version','previous_status','created_at','updated_at'}}


def _current(db, owner, raw, *, lock=False):
    query = select(RESEARCH).where(RESEARCH.c.owner_uid==owner,RESEARCH.c.id==_uid(raw))
    if lock:
        query = query.with_for_update()
    row = db.execute(query).mappings().one_or_none()
    if row is None:
        raise ResearchNotFound()
    return row


def _validate(db, payload, *, initial=False):
    fields = FIELDS if initial else EDIT_FIELDS
    if not isinstance(payload,dict) or set(payload)!=fields:
        raise ValueError('Проверьте поля исследования')
    values = dict(payload)
    for key in fields & TEXT_LIMITS.keys():
        value=values[key]
        if not isinstance(value,str) or len(value)>TEXT_LIMITS[key] or '\0' in value or any(0xD800<=ord(c)<=0xDFFF for c in value):
            raise ValueError('Некорректный текст исследования')
    if not values['title'].strip():
        values['title'] = ''
    if initial and not (values['title'] or values['initial_intent'].strip()):
        raise ValueError('Укажите название или первоначальный замысел')
    if values['status'] not in STATES[:-1]:
        raise ValueError('Некорректное состояние')
    priority=values['priority']
    if priority is not None and (type(priority) is not int or not 0<=priority<=100):
        raise ValueError('Некорректный приоритет')
    type_id=values['type_id']
    if type_id is not None:
        type_id=_uid(type_id)
        if not db.scalar(select(PUBLICATION_TYPES.c.id).where(PUBLICATION_TYPES.c.id==type_id)):
            raise ValueError('Тип исследования не найден')
    values['type_id']=type_id
    return values


def _record(db, owner, row, operation):
    value=_payload(row)
    db.execute(insert(REVISIONS).values(research_id=row['id'],version=row['version'],actor_uid=owner,snapshot=value,operation=operation))
    return value


def create(db, owner, payload):
    if not isinstance(payload,dict) or set(payload)!=FIELDS|{'uid'}:
        raise ValueError('Проверьте параметры создания')
    uid=_creation_uid(payload['uid'])
    values=_validate(db,{key:payload[key] for key in FIELDS},initial=True)
    fingerprint=sha256(json.dumps(payload,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()
    query=pg_insert(RESEARCH).values(id=uid,owner_uid=owner,version=1,creation_hash=fingerprint,**values)
    row=db.execute(query.on_conflict_do_nothing(index_elements=[RESEARCH.c.id]).returning(*RESEARCH.c)).mappings().one_or_none()
    if row is not None:
        return _record(db,owner,row,'create'),True
    try:
        current=_current(db,owner,str(uid))
    except ResearchNotFound:
        raise ResearchConflict() from None
    if current['creation_hash']!=fingerprint:
        raise ResearchConflict()
    return _payload(current),False


def read(db, owner, raw):
    return _payload(_current(db,owner,raw))


def change(db, owner, raw, payload):
    if not isinstance(payload,dict) or type(payload.get('expected_version')) is not int:
        raise ValueError('Укажите версию')
    row=_current(db,owner,raw,lock=True)
    if row['version']!=payload['expected_version']:
        raise ResearchConflict()
    operation=payload.get('operation')
    if operation=='revise' and set(payload)=={'operation','expected_version','fields'}:
        if row['status']=='archived':
            raise ResearchConflict()
        values=_validate(db,payload['fields'])
        if not (values['title'] or row['initial_intent'].strip()):
            raise ValueError('Укажите название или первоначальный замысел')
    elif operation in ('archive','restore') and set(payload)=={'operation','expected_version'}:
        archived=row['status']=='archived'
        if archived!=(operation=='restore'):
            raise ResearchConflict()
        values={'status':row['previous_status'],'previous_status':None} if archived else {'status':'archived','previous_status':row['status']}
    else:
        raise ValueError('Проверьте операцию')
    if all(row[k]==v for k,v in values.items()):
        return _payload(row)
    result=db.execute(update(RESEARCH).where(RESEARCH.c.id==row['id'],RESEARCH.c.owner_uid==owner)
                      .values(**values,version=row['version']+1,updated_at=func.clock_timestamp())
                      .returning(*RESEARCH.c)).mappings().one()
    return _record(db,owner,result,operation)


def list_research(db, owner, params):
    if set(params)-{'status','priority','before'}:
        raise ValueError('Некорректный фильтр')
    label=case((RESEARCH.c.title=='',func.left(func.ltrim(RESEARCH.c.initial_intent),120)),else_=RESEARCH.c.title).label('label')
    query=select(RESEARCH.c.id,RESEARCH.c.title,label,RESEARCH.c.status,RESEARCH.c.priority,RESEARCH.c.version,RESEARCH.c.updated_at).where(RESEARCH.c.owner_uid==owner)
    state=params.get('status')
    if state is not None:
        if state not in STATES:
            raise ValueError('Некорректное состояние')
        query=query.where(RESEARCH.c.status==state)
    if 'priority' in params:
        raw=params['priority']
        if not raw.isascii() or not raw.isdecimal() or len(raw)>3 or not 0<=int(raw)<=100:
            raise ValueError('Некорректный приоритет')
        query=query.where(RESEARCH.c.priority==int(raw))
    before=params.get('before')
    if before is not None:
        if len(before)>80:
            raise ValueError('Некорректный курсор')
        stamp,sep,identifier=before.partition('|')
        if not sep:
            raise ValueError('Некорректный курсор')
        date=datetime.fromisoformat(stamp)
        if date.tzinfo is None:
            raise ValueError('Некорректный курсор')
        query=query.where(tuple_(RESEARCH.c.updated_at,RESEARCH.c.id)<(date,_uid(identifier)))
    rows=db.execute(query.order_by(RESEARCH.c.updated_at.desc(),RESEARCH.c.id.desc()).limit(PAGE+1)).mappings().all()
    items=[{**dict(row),'id':str(row['id']),'updated_at':row['updated_at'].isoformat()} for row in rows[:PAGE]]
    return {'items':items,'before':items[-1]['updated_at']+'|'+items[-1]['id'] if len(rows)>PAGE else None}


def history(db,owner,raw,before=None):
    row=_current(db,owner,raw)
    query=select(REVISIONS.c.version,REVISIONS.c.operation,REVISIONS.c.created_at).where(REVISIONS.c.research_id==row['id'])
    if before is not None:
        if not before.isascii() or not before.isdecimal() or len(before)>9 or int(before)<1:
            raise ValueError('Некорректный курсор')
        query=query.where(REVISIONS.c.version<int(before))
    rows=db.execute(query.order_by(REVISIONS.c.version.desc()).limit(PAGE+1)).mappings().all()
    return {'items':[{**dict(r),'created_at':r['created_at'].isoformat()} for r in rows[:PAGE]],'before':str(rows[PAGE-1]['version']) if len(rows)>PAGE else None}


def revision(db,owner,raw,version):
    row=_current(db,owner,raw)
    result=db.execute(select(REVISIONS.c.snapshot).where(REVISIONS.c.research_id==row['id'],REVISIONS.c.version==version)).scalar_one_or_none()
    if result is None:
        raise ResearchNotFound()
    return result
