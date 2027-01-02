"""Track an exact author-note revision, not a copied note or publication."""
from datetime import datetime,date
from sqlalchemy import DateTime, Date, Integer, SmallInteger, Uuid, column, table, select, insert, update, delete, func, tuple_
from sqlalchemy.dialects.postgresql import JSONB, insert as pg_insert
from components.editorial_research import ResearchConflict,ResearchNotFound,_uid,_current
from components.editorial_notes import _get as get_note,revision as note_revision
from components.editorial_sources_private import USES,USE_REVS,digest,bounded
from components.editorial_drafts import _creation_uid
from components.editorial_metadata import plain

KINDS=('question','hypothesis','thesis','argument','counterargument','check','action')
STATES=('open','in_progress','deferred','completed','archived')
VERIFICATIONS=('unknown','pending','partial','verified','disputed','rejected')
PURPOSES=('supports','contradicts','context')
FIELDS={'kind','title','state','verification','priority','position','outcome','due_on','evidence'}
CLAIMS=table('research_claims',column('id',Uuid),column('research_id',Uuid),column('note_id',Uuid),column('note_version',Integer),
    column('kind'),column('title'),column('state'),column('verification'),column('priority',SmallInteger),column('position',Integer),
    column('outcome'),column('due_on',Date),column('version',Integer),column('creation_hash'),
    column('created_at',DateTime(timezone=True)),column('updated_at',DateTime(timezone=True)))
EVIDENCE=table('research_claim_evidence',column('claim_id',Uuid),column('use_id',Uuid),column('use_version',Integer),column('purpose'))
REVISIONS=table('research_claim_revisions',column('claim_id',Uuid),column('version',Integer),column('actor_uid',Uuid),column('snapshot',JSONB),column('created_at',DateTime(timezone=True)))
PAGE=30


def _out(db,row,records=None):
    fields={k:(str(v) if k in ('id','research_id','note_id') else v.isoformat() if isinstance(v,(date,datetime)) else v) for k,v in row.items() if k!='creation_hash'}
    if records is None:records=db.execute(select(EVIDENCE.c.use_id,EVIDENCE.c.use_version,EVIDENCE.c.purpose).where(EVIDENCE.c.claim_id==row['id']).order_by(EVIDENCE.c.use_id)).mappings().all()
    fields['evidence']=[{**dict(r),'use_id':str(r['use_id'])} for r in records]
    return fields


def _get(db,owner,research_id,uid,*,lock=False):
    parent=_current(db,owner,research_id,lock=lock)
    if lock and parent['status']=='archived':raise ResearchConflict()
    q=select(CLAIMS).where(CLAIMS.c.id==_uid(uid),CLAIMS.c.research_id==parent['id'])
    if lock:q=q.with_for_update()
    row=db.execute(q).mappings().one_or_none()
    if row is None:raise ResearchNotFound()
    return row


def _fields(db,research,payload):
    if not isinstance(payload,dict) or set(payload)!=FIELDS:raise ValueError()
    v=dict(payload)
    if v['kind'] not in KINDS or v['state'] not in STATES or v['verification'] not in VERIFICATIONS:raise ValueError()
    v['title']=plain(v['title'],255);v['outcome']=bounded(v['outcome'],16384)
    if v['priority'] is not None and (type(v['priority']) is not int or not 0<=v['priority']<=100):raise ValueError()
    if type(v['position']) is not int or not 0<=v['position']<=10000:raise ValueError()
    if v['due_on'] is not None:
        if not isinstance(v['due_on'],str) or len(v['due_on'])!=10:raise ValueError()
        v['due_on']=date.fromisoformat(v['due_on'])
        if v['due_on'].isoformat()!=payload['due_on']:raise ValueError()
    if v['verification'] in ('partial','verified','disputed','rejected') and not v['outcome']:raise ValueError()
    items=v.pop('evidence')
    if not isinstance(items,list) or len(items)>20:raise ValueError()
    refs=[];seen=set();verified_support=False
    for ref in items:
        if not isinstance(ref,dict) or set(ref)!={'use_id','use_version','purpose'} or ref['purpose'] not in PURPOSES or type(ref['use_version']) is not int or not 1<=ref['use_version']<=2147483647:raise ValueError()
        uid=_uid(ref['use_id'])
        if uid in seen:raise ValueError()
        seen.add(uid)
        verification=db.scalar(select(USE_REVS.c.snapshot['verification'].astext).select_from(USE_REVS.join(USES,USES.c.id==USE_REVS.c.use_id)).where(USES.c.research_id==research,USE_REVS.c.use_id==uid,USE_REVS.c.version==ref['use_version']))
        if verification is None:raise ResearchNotFound()
        if ref['purpose']=='supports' and verification=='verified':verified_support=True
        refs.append({'use_id':uid,'use_version':ref['use_version'],'purpose':ref['purpose']})
    # A human can mark a partial/rejected thought with an explanation alone.
    # A verified assertion needs at least one manually verified supporting evidence revision.
    if v['verification']=='verified' and not verified_support:raise ValueError()
    return v,sorted(refs,key=lambda r:str(r['use_id']))


def _record(db,owner,row,refs):
    db.execute(delete(EVIDENCE).where(EVIDENCE.c.claim_id==row['id']))
    if refs:db.execute(insert(EVIDENCE),[{**r,'claim_id':row['id']} for r in refs])
    out=_out(db,row)
    db.execute(insert(REVISIONS).values(claim_id=row['id'],version=row['version'],actor_uid=owner,snapshot=out))
    return out


def create(db,owner,research_id,payload):
    if not isinstance(payload,dict) or set(payload)!=FIELDS|{'uid','note_id','note_version'}:raise ValueError()
    parent=_current(db,owner,research_id,lock=True)
    if parent['status']=='archived':raise ResearchConflict()
    uid=_creation_uid(payload['uid']);h=digest(payload)
    old=db.execute(select(CLAIMS).where(CLAIMS.c.id==uid,CLAIMS.c.research_id==parent['id'])).mappings().one_or_none()
    if old:
        if old['creation_hash']!=h:raise ResearchConflict()
        return db.scalar(select(REVISIONS.c.snapshot).where(REVISIONS.c.claim_id==uid,REVISIONS.c.version==1)),False
    if db.scalar(select(func.count()).select_from(CLAIMS).where(CLAIMS.c.research_id==parent['id']))>=250:raise ValueError()
    note=get_note(db,owner,payload['note_id'])
    if note['status']=='trashed':raise ResearchNotFound()
    version=payload['note_version']
    if type(version) is not int or not 1<=version<=2147483647:raise ValueError()
    # Existing immutable note revision must be readable by the owner. Never copy
    # its text to the claim table or change it as a side effect.
    note_revision(db,owner,payload['note_id'],version)
    values,refs=_fields(db,parent['id'],{k:payload[k] for k in FIELDS})
    row=db.execute(pg_insert(CLAIMS).values(id=uid,research_id=parent['id'],note_id=note['id'],note_version=version,version=1,creation_hash=h,**values).on_conflict_do_nothing(index_elements=[CLAIMS.c.id]).returning(*CLAIMS.c)).mappings().one_or_none()
    if not row:raise ResearchConflict()
    return _record(db,owner,row,refs),True


def read(db,owner,research_id,uid):
    return _out(db,_get(db,owner,research_id,uid))


def change(db,owner,research_id,uid,payload):
    if not isinstance(payload,dict) or set(payload)!=FIELDS|{'expected_version'}:raise ValueError()
    row=_get(db,owner,research_id,uid,lock=True);version=payload['expected_version']
    if type(version) is not int or version!=row['version'] or version>=2147483647:raise ResearchConflict()
    values,refs=_fields(db,row['research_id'],{k:payload[k] for k in FIELDS})
    before=_out(db,row)
    if all(row[k]==v for k,v in values.items()) and before['evidence']==[{**r,'use_id':str(r['use_id'])} for r in refs]:return before
    replacement=db.execute(update(CLAIMS).where(CLAIMS.c.id==row['id']).values(version=version+1,updated_at=func.now(),**values).returning(*CLAIMS.c)).mappings().one()
    return _record(db,owner,replacement,refs)


def list_claims(db,owner,research_id,params):
    if set(params)-{'before','state'}:raise ValueError()
    parent=_current(db,owner,research_id)
    q=select(CLAIMS).where(CLAIMS.c.research_id==parent['id'])
    if 'state' in params:
        if params['state'] not in STATES:raise ValueError()
        q=q.where(CLAIMS.c.state==params['state'])
    if 'before' in params:
        position,sep,identifier=params['before'].partition('|')
        if not sep or not position.isascii() or not position.isdecimal() or len(position)>5 or int(position)>10000:raise ValueError()
        q=q.where(tuple_(CLAIMS.c.position,CLAIMS.c.id)>tuple_(int(position),_uid(identifier)))
    rows=db.execute(q.order_by(CLAIMS.c.position,CLAIMS.c.id).limit(PAGE+1)).mappings().all()
    grouped={r['id']:[] for r in rows[:PAGE]}
    if grouped:
        for entry in db.execute(select(EVIDENCE).where(EVIDENCE.c.claim_id.in_(grouped)).order_by(EVIDENCE.c.use_id)).mappings():
            grouped[entry['claim_id']].append({k:entry[k] for k in ('use_id','use_version','purpose')})
    return {'items':[_out(db,r,grouped[r['id']]) for r in rows[:PAGE]],'before':f"{rows[PAGE-1]['position']}|{rows[PAGE-1]['id']}" if len(rows)>PAGE else None}


def revision(db,owner,research_id,uid,version):
    row=_get(db,owner,research_id,uid)
    result=db.scalar(select(REVISIONS.c.snapshot).where(REVISIONS.c.claim_id==row['id'],REVISIONS.c.version==version))
    if result is None:raise ResearchNotFound()
    return result


def history(db,owner,research_id,uid,params):
    row=_get(db,owner,research_id,uid)
    if set(params)-{'before'}:raise ValueError()
    q=select(REVISIONS.c.version,REVISIONS.c.created_at).where(REVISIONS.c.claim_id==row['id'])
    if 'before' in params:
        v=params['before']
        if not v.isascii() or not v.isdecimal() or len(v)>9 or int(v)<1:raise ValueError()
        q=q.where(REVISIONS.c.version<int(v))
    rows=db.execute(q.order_by(REVISIONS.c.version.desc()).limit(PAGE+1)).mappings().all()
    return {'items':[{'version':r['version'],'created_at':r['created_at'].isoformat()} for r in rows[:PAGE]],'before':str(rows[PAGE-1]['version']) if len(rows)>PAGE else None}
