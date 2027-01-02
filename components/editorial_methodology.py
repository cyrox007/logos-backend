"""Author-owned configurable direction and methodology records with exact revision pins."""
from datetime import datetime,timezone
from hashlib import sha256
import json
from uuid import UUID,uuid4
from sqlalchemy import Integer,Uuid,DateTime,column,table,select,insert,update,delete,func,or_
from sqlalchemy.dialects.postgresql import JSONB,insert as pg_insert
from components.editorial_research import _uid,_current,ResearchNotFound,ResearchConflict,PAGE
from components.editorial_drafts import _creation_uid
from components.auth.editor_permissions import EditorPermissionDenied

KINDS=('general','direction','template','criteria','position','instruction')
DIR_FIELDS={'name','description'}
METHOD_FIELDS={'kind','title','body','checklist','direction_id','direction_version'}
COMMON=(('id',Uuid),('owner_uid',Uuid),('status',None),('version',Integer),('creation_hash',None),('created_at',DateTime(timezone=True)),('updated_at',DateTime(timezone=True)))
def _columns(spec):return [column(k,t) if t else column(k) for k,t in spec]
DIRECTIONS=table('research_directions',*_columns(COMMON),column('name'),column('description'))
METHODS=table('methodologies',*_columns(COMMON),column('kind'),column('title'),column('body'),column('checklist',JSONB),column('direction_id',Uuid),column('direction_version',Integer))
DR=table('research_direction_revisions',column('direction_id',Uuid),column('version',Integer),column('actor_uid',Uuid),column('snapshot',JSONB),column('created_at',DateTime(timezone=True)))
MR=table('methodology_revisions',column('methodology_id',Uuid),column('version',Integer),column('actor_uid',Uuid),column('snapshot',JSONB),column('created_at',DateTime(timezone=True)))
PINS=table('research_methodology_pins',column('id',Uuid),column('research_id',Uuid),column('kind'),column('direction_id',Uuid),column('direction_version',Integer),column('methodology_id',Uuid),column('methodology_revision',Integer),column('actor_uid',Uuid))
STATE=table('researches',column('id',Uuid),column('owner_uid',Uuid),column('methodology_version',Integer))
EVENTS=table('research_methodology_events',column('research_id',Uuid),column('version',Integer),column('actor_uid',Uuid),column('operation'),column('pin',JSONB))
MAPPING={'direction':(DIRECTIONS,DR,'direction_id',DIR_FIELDS),'methodology':(METHODS,MR,'methodology_id',METHOD_FIELDS)}


def _mapping(kind):
    if kind not in MAPPING:raise ValueError()
    return MAPPING[kind]


def _scope(kind,t,owner):return or_(t.c.owner_uid==owner,t.c.owner_uid.is_(None)) if kind=='direction' else t.c.owner_uid==owner


def _time(value):return value.astimezone(timezone.utc).isoformat()


def _value(kind,row):
    fields=MAPPING[kind][3]
    result={k:str(row[k]) if isinstance(row[k],UUID) else _time(row[k]) if isinstance(row[k],datetime) else row[k] for k in fields|{'id','status','version','created_at','updated_at'}}
    result['is_default']=row['owner_uid'] is None
    return result


def _get(db,owner,kind,raw,lock=False):
    target,_,_,_=_mapping(kind);q=select(target).where(target.c.id==_uid(raw),_scope(kind,target,owner))
    if lock:q=q.with_for_update()
    row=db.execute(q).mappings().one_or_none()
    if row is None:raise ResearchNotFound()
    return row


def _revision(db,owner,kind,raw,version):
    _,revs,ref,_=_mapping(kind);row=_get(db,owner,kind,raw)
    if type(version) is not int or version<1:raise ValueError()
    snapshot=db.execute(select(revs.c.snapshot).where(revs.c[ref]==row['id'],revs.c.version==version)).scalar_one_or_none()
    if snapshot is None:raise ResearchNotFound()
    return snapshot


def _method_view(db,owner,kind,snapshot):
    # The historical direction identity/label is resolved from its immutable
    # pinned revision. Current label/status are explicit, not snapshot values.
    if kind!='methodology':return snapshot
    ref=None
    if snapshot['direction_id'] is not None:
        current=_get(db,owner,'direction',snapshot['direction_id'])
        pinned=_revision(db,owner,'direction',snapshot['direction_id'],snapshot['direction_version'])
        ref={'pinned_name':pinned['name'],'pinned_version':pinned['version'],
             'current_name':current['name'],'current_version':current['version'],'current_status':current['status']}
    return {**snapshot,'direction_reference':ref}


def _string(value,limit,required=False):
    if not isinstance(value,str) or len(value)>limit or '\0' in value or any(0xD800<=ord(c)<=0xDFFF for c in value) or (required and not value.strip()):raise ValueError()
    return value


def _validate(db,owner,kind,payload):
    _,_,_,fields=_mapping(kind)
    if not isinstance(payload,dict) or set(payload)!=fields:raise ValueError()
    values=dict(payload)
    if kind=='direction':
        _string(values['name'],150,True);_string(values['description'],8000)
    else:
        if values['kind'] not in KINDS:raise ValueError()
        _string(values['title'],255,True);_string(values['body'],32768)
        if len(values['body'].encode())>32768:raise ValueError()
        checklist=values['checklist']
        if not isinstance(checklist,list) or len(checklist)>50:raise ValueError()
        for item in checklist:_string(item,500,True)
        if not (values['body'].strip() or checklist):raise ValueError()
        direction=values['direction_id'];version=values['direction_version']
        if direction is None:
            if version is not None:raise ValueError()
        else:
            chosen=_revision(db,owner,'direction',direction,version)
            if chosen['status']!='active':raise ResearchConflict()
            values['direction_id']=_uid(direction)
    return values


def _record(db,owner,kind,row):
    _,revs,ref,_=_mapping(kind);snapshot=_value(kind,row)
    db.execute(insert(revs).values(**{ref:row['id']},version=row['version'],actor_uid=owner,snapshot=snapshot))
    return _method_view(db,owner,kind,snapshot)


def _create(db,owner,kind,payload):
    target,_,_,fields=_mapping(kind)
    if not isinstance(payload,dict) or set(payload)!=fields|{'uid'}:raise ValueError()
    uid=_creation_uid(payload['uid']);values=_validate(db,owner,kind,{k:payload[k] for k in fields})
    digest=sha256(json.dumps(payload,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()
    row=db.execute(pg_insert(target).values(id=uid,owner_uid=owner,status='active',version=1,creation_hash=digest,**values).on_conflict_do_nothing(index_elements=[target.c.id]).returning(*target.c)).mappings().one_or_none()
    if row is not None:return _record(db,owner,kind,row),True
    try:row=_get(db,owner,kind,str(uid))
    except ResearchNotFound:raise ResearchConflict() from None
    if row['owner_uid']!=owner or row['creation_hash']!=digest:raise ResearchConflict()
    return _method_view(db,owner,kind,_value(kind,row)),False


def create_direction(db,owner,payload):return _create(db,owner,'direction',payload)
def create_methodology(db,owner,payload):return _create(db,owner,'methodology',payload)
def read(db,owner,kind,raw):return _method_view(db,owner,kind,_value(kind,_get(db,owner,kind,raw)))


def change(db,owner,kind,raw,payload):
    target,_,_,_=_mapping(kind);row=_get(db,owner,kind,raw,True)
    if row['owner_uid']!=owner:raise EditorPermissionDenied()
    if not isinstance(payload,dict) or type(payload.get('expected_version')) is not int:raise ValueError()
    if row['version']!=payload['expected_version']:raise ResearchConflict()
    operation=payload.get('operation');status=row['status']
    if operation=='revise' and set(payload)=={'operation','expected_version','fields'}:
        if status!='active':raise ResearchConflict()
        values=_validate(db,owner,kind,payload['fields'])
    elif set(payload)=={'operation','expected_version'}:
        if operation=='archive' and status=='active':values={'status':'archived'}
        elif operation=='restore' and status=='archived':values={'status':'active'}
        else:raise ResearchConflict()
    else:raise ValueError()
    if all(row[k]==v for k,v in values.items()):return _method_view(db,owner,kind,_value(kind,row))
    updated=db.execute(update(target).where(target.c.id==row['id'],target.c.owner_uid==owner).values(**values,version=row['version']+1,updated_at=func.clock_timestamp()).returning(*target.c)).mappings().one()
    return _record(db,owner,kind,updated)


def list_entries(db,owner,kind,params):
    target,_,_,_=_mapping(kind)
    if set(params)-({'status','before','kind'} if kind=='methodology' else {'status','before'}):raise ValueError()
    label=target.c.name if kind=='direction' else target.c.title
    q=select(target.c.id,label.label('label'),target.c.owner_uid,target.c.status,target.c.version,*([target.c.kind] if kind=='methodology' else [])).where(_scope(kind,target,owner))
    status=params.get('status','active')
    if status not in ('active','archived'):raise ValueError()
    q=q.where(target.c.status==status)
    if 'kind' in params:
        if params['kind'] not in KINDS:raise ValueError()
        q=q.where(target.c.kind==params['kind'])
    if 'before' in params:q=q.where(target.c.id>_uid(params['before']))
    rows=db.execute(q.order_by(target.c.id).limit(PAGE+1)).mappings().all()
    items=[{'id':str(r['id']),'label':r['label'],'version':r['version'],'status':r['status'],'is_default':r['owner_uid'] is None,**({'kind':r['kind']} if kind=='methodology' else {})} for r in rows[:PAGE]]
    return {'items':items,'before':items[-1]['id'] if len(rows)>PAGE else None}


def history(db,owner,kind,raw,params):
    if set(params)-{'before'}:raise ValueError()
    _,revs,ref,_=_mapping(kind);row=_get(db,owner,kind,raw);q=select(revs.c.version,revs.c.created_at,revs.c.snapshot['status'].astext.label('status')).where(revs.c[ref]==row['id'])
    if 'before' in params:
        value=params['before']
        if not value.isascii() or not value.isdecimal() or len(value)>9 or int(value)<1:raise ValueError()
        q=q.where(revs.c.version<int(value))
    rows=db.execute(q.order_by(revs.c.version.desc()).limit(PAGE+1)).mappings().all()
    return {'items':[{'version':r['version'],'created_at':_time(r['created_at']),'status':r['status']} for r in rows[:PAGE]],'before':str(rows[PAGE-1]['version']) if len(rows)>PAGE else None}


def revision(db,owner,kind,raw,version):return _method_view(db,owner,kind,_revision(db,owner,kind,raw,version))


def _pin_fields(kind):return ('direction_id','direction_version') if kind=='direction' else ('methodology_id','methodology_revision')

def _pin_entry(row):
    key,rev=_pin_fields(row['kind']);return {'id':str(row['id']),'kind':row['kind'],'target_id':str(row[key]),'target_version':row[rev]}

def _state(db,owner,rid):return db.scalar(select(STATE.c.methodology_version).where(STATE.c.id==rid,STATE.c.owner_uid==owner))


def pins(db,owner,raw):
    research=_current(db,owner,raw,lock=True);rid=research['id'];version=_state(db,owner,rid)
    rows=db.execute(select(PINS).where(PINS.c.research_id==rid).order_by(PINS.c.id).limit(51)).mappings().all()
    if len(rows)>50:raise ResearchConflict()
    # Batch current visibility and exact revision snapshots per kind; no
    # private content in the list itself, only pinned label/version.
    items=[]
    for kind in MAPPING:
        target,revs,ref,_=_mapping(kind);key,rev=_pin_fields(kind);selected=[r for r in rows if r['kind']==kind]
        if not selected:continue
        ids=[r[key] for r in selected];visible={r[0] for r in db.execute(select(target.c.id).where(target.c.id.in_(ids),_scope(kind,target,owner))).all()}
        allowed=[r for r in selected if r[key] in visible]
        if allowed:
            from sqlalchemy import tuple_
            pairs=[(r[key],r[rev]) for r in allowed];label=revs.c.snapshot['name' if kind=='direction' else 'title'].astext.label('label')
            labels={(r[ref],r['version']):r['label'] for r in db.execute(select(revs.c[ref],revs.c.version,label).where(tuple_(revs.c[ref],revs.c.version).in_(pairs))).mappings()}
            items += [{**_pin_entry(r),'label':labels[(r[key],r[rev])]} for r in allowed]
    last=None
    if version:
        event=db.execute(select(EVENTS.c.operation,EVENTS.c.pin).where(EVENTS.c.research_id==rid,EVENTS.c.version==version)).mappings().one();value=event['pin']
        try:_revision(db,owner,value['kind'],value['target_id'],value['target_version'])
        except ResearchNotFound:pass
        else:last={'operation':event['operation'],'pin_id':value['id'],'version':version}
    return {'research_id':str(rid),'version':version,'items':items,'last_change':last}


def change_pins(db,owner,raw,payload):
    if not isinstance(payload,dict) or type(payload.get('expected_version')) is not int or payload['expected_version']<0:raise ValueError()
    research=_current(db,owner,raw,lock=True);rid=research['id'];version=_state(db,owner,rid)
    if research['status']=='archived' or version!=payload['expected_version']:raise ResearchConflict()
    op=payload.get('operation')
    if op=='pin' and set(payload)=={'operation','expected_version','kind','target_id','target_version'}:
        kind=payload['kind'];_mapping(kind);key,rev=_pin_fields(kind);uid=_uid(payload['target_id']);target_version=payload['target_version']
        snapshot=_revision(db,owner,kind,str(uid),target_version)
        if snapshot['status']!='active':raise ResearchConflict()
        existing=db.execute(select(PINS).where(PINS.c.research_id==rid,PINS.c[key]==uid)).mappings().one_or_none()
        if existing:
            if existing[rev]!=target_version:raise ResearchConflict()
            return pins(db,owner,raw)
        if db.scalar(select(func.count()).select_from(PINS).where(PINS.c.research_id==rid))>=50:raise ResearchConflict()
        row=db.execute(insert(PINS).values(id=uuid4(),research_id=rid,kind=kind,actor_uid=owner,**{key:uid,rev:target_version}).returning(*PINS.c)).mappings().one()
    elif op=='unpin' and set(payload)=={'operation','expected_version','pin_id'}:
        row=db.execute(select(PINS).where(PINS.c.research_id==rid,PINS.c.id==_uid(payload['pin_id']))).mappings().one_or_none()
        if row is None:raise ResearchNotFound()
        key,rev=_pin_fields(row['kind']);_revision(db,owner,row['kind'],str(row[key]),row[rev]);db.execute(delete(PINS).where(PINS.c.research_id==rid,PINS.c.id==row['id']))
    else:raise ValueError()
    db.execute(update(STATE).where(STATE.c.id==rid,STATE.c.owner_uid==owner).values(methodology_version=version+1))
    db.execute(insert(EVENTS).values(research_id=rid,version=version+1,actor_uid=owner,operation=op,pin=_pin_entry(row)))
    return pins(db,owner,raw)
