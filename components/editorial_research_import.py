"""M13.7.1: exact private UTF-8 initial intent, durable research origin, never overwrite."""
from hashlib import sha256
import re
from sqlalchemy import DateTime,Integer,LargeBinary,Uuid,column,func,insert,select,table,text,tuple_
from components import editorial_research as research
from components.editorial_drafts import _creation_uid
from components.editorial_note_import import digest,key,IDENTITY

RECEIPTS=table('research_registry_import_receipts',column('id',Uuid),column('owner_uid',Uuid),
    *(column(k) for k in IDENTITY),column('research_id',Uuid),column('source_revision'),column('source_sha256'),
    column('request_hash'),column('original',LargeBinary),column('original_size',Integer),column('target_version',Integer),
    column('created_at',DateTime(timezone=True)))
FIELDS=set(IDENTITY)|{'uid','source_revision','source_sha256','format','original','metadata'}
META={'title','type_id','priority','status'}
MAX_BYTES=32000;MAX_OWNER_BYTES=1024*1024;MAX_TOTAL_BYTES=8*1024*1024
MAX_OWNER_RECEIPTS=64;MAX_TOTAL_RECEIPTS=512;PAGE=20


def _prepare(db,payload):
    if not isinstance(payload,dict) or set(payload)!=FIELDS or payload['format']!='text':raise ValueError()
    uid=_creation_uid(payload['uid']);provider=payload['provider']
    if provider not in ('local','google_docs_export'):raise ValueError()
    identity={name:key(payload[name],80 if name=='logical_role' else 160) if name!='provider' else provider for name in IDENTITY}
    rev=key(payload['source_revision'],160);source_sha=payload['source_sha256'];raw=payload['original']
    if not isinstance(raw,str) or not raw.strip() or len(raw)>research.TEXT_LIMITS['initial_intent'] or '\0' in raw or any(0xd800<=ord(c)<=0xdfff for c in raw):raise ValueError()
    original=raw.encode('utf-8')
    if len(original)>MAX_BYTES or not isinstance(source_sha,str) or sha256(original).hexdigest()!=source_sha:raise ValueError()
    metadata=payload['metadata']
    if not isinstance(metadata,dict) or set(metadata)!=META:raise ValueError()
    fields={**metadata,'initial_intent':raw,'subject':'','motivation':'','overview':'','next_action':'','readiness':''}
    research._validate(db,fields,initial=True)
    request_hash=digest({'identity':identity,'source_revision':rev,'source_sha256':source_sha,'metadata':metadata,'format':'text','policy_version':1})
    return uid,identity,rev,source_sha,original,fields,request_hash


def _fields():return [v for v in RECEIPTS.c if v.key!='original']


def _mapped(db,owner,ident,lock=False):
    q=select(*_fields()).where(RECEIPTS.c.owner_uid==owner,*(RECEIPTS.c[k]==v for k,v in ident.items()))
    if lock:q=q.with_for_update()
    return db.execute(q).mappings().one_or_none()


def _by_uid(db,owner,uid):return db.execute(select(*_fields()).where(RECEIPTS.c.owner_uid==owner,RECEIPTS.c.id==uid)).mappings().one_or_none()


def _receipt(db,owner,row):
    # The current target remains private. An archived or manually revised
    # target does not invalidate the historical original receipt.
    current=research._current(db,owner,str(row['research_id']))
    return {'receipt_id':str(row['id']),'research_id':str(row['research_id']),
            **{k:row[k] for k in IDENTITY},'source_revision':row['source_revision'],'source_sha256':row['source_sha256'],
            'source_format':'text','original_size':row['original_size'],'target_version':row['target_version'],
            'current_version':current['version'],'current_status':current['status'],'policy_version':1}


def _plan(db,owner,prepared,lock=False):
    uid,ident,rev,sha,original,fields,request_hash=prepared
    mapped=_mapped(db,owner,ident,lock);by_uid=_by_uid(db,owner,uid)
    if by_uid is not None and (mapped is None or by_uid['id']!=mapped['id']):raise research.ResearchConflict()
    receipt=None if mapped is None else _receipt(db,owner,mapped)
    state='new' if mapped is None else 'already_imported' if mapped['request_hash']==request_hash else 'origin_conflict'
    # No automatic update or matching by title/content. New intent is stable;
    # the exact actor, creation uid and immutable request are bound to preview.
    token=digest({'owner':str(owner),'uid':str(uid),'hash':request_hash,'state':state,'mapped':receipt['receipt_id'] if receipt else None})
    return {'state':state,'preview_token':token,'source_sha256':sha,'source_revision':rev,'original_size':len(original),
            'source_format':'text','policy_version':1,'receipt':receipt}


def preview(db,owner,payload):return _plan(db,owner,_prepare(db,payload))


def _reserve(db,owner,amount):
    # Dedicated small registry original allowance. It does not relax the
    # existing larger note/article/media quotas. Bounded under one DB lock.
    c=RECEIPTS.c
    owned=db.execute(select(func.count(),func.coalesce(func.sum(c.original_size),0)).where(c.owner_uid==owner)).one()
    total=db.execute(select(func.count(),func.coalesce(func.sum(c.original_size),0))).one()
    if owned[0]>=MAX_OWNER_RECEIPTS or owned[1]+amount>MAX_OWNER_BYTES or total[0]>=MAX_TOTAL_RECEIPTS or total[1]+amount>MAX_TOTAL_BYTES:
        raise research.ResearchConflict()


def commit(db,owner,payload):
    if not isinstance(payload,dict) or set(payload)!=FIELDS|{'preview_token'} or not isinstance(payload['preview_token'],str) or not re.fullmatch(r'[0-9a-f]{64}',payload['preview_token']):raise ValueError()
    prepared=_prepare(db,{k:payload[k] for k in FIELDS});uid,identity,rev,sha,original,fields,request_hash=prepared
    # Serialize source identity and quota; same request retry after lost ACK
    # returns the original receipt even after later manual revision/archive.
    db.execute(text('SELECT pg_advisory_xact_lock(485921,1360)'))
    plan=_plan(db,owner,prepared,lock=True)
    if plan['state']=='already_imported':return plan['receipt'],False
    if plan['state']!='new' or payload['preview_token']!=plan['preview_token']:raise research.ResearchConflict()
    _reserve(db,owner,len(original))
    value,created=research.create(db,owner,{'uid':str(uid),**fields})
    # A previously manually created research with a coincident identical uid
    # is never silently claimed by the importer. Explicit association is M14.
    if not created or value['version']!=1: raise research.ResearchConflict()
    row=db.execute(insert(RECEIPTS).values(id=uid,owner_uid=owner,research_id=uid,**identity,source_revision=rev,
        source_sha256=sha,request_hash=request_hash,original=original,original_size=len(original),target_version=1).returning(*_fields())).mappings().one()
    return _receipt(db,owner,row),True


def get_receipt(db,owner,raw):
    row=_by_uid(db,owner,research._uid(raw))
    if row is None:raise research.ResearchNotFound()
    return _receipt(db,owner,row)


def original(db,owner,raw):
    row=db.execute(select(RECEIPTS.c.research_id,RECEIPTS.c.source_sha256,RECEIPTS.c.original,RECEIPTS.c.original_size).where(
        RECEIPTS.c.owner_uid==owner,RECEIPTS.c.id==research._uid(raw))).mappings().one_or_none()
    if row is None:raise research.ResearchNotFound()
    research._current(db,owner,str(row['research_id']))
    data=bytes(row['original'])
    if len(data)!=row['original_size'] or sha256(data).hexdigest()!=row['source_sha256']:raise research.ResearchConflict()
    return {'source_sha256':row['source_sha256'],'source_format':'text','original_size':row['original_size'],'original':data.decode('utf-8')}


def list_receipts(db,owner,params):
    if set(params)-{'before'}:raise ValueError()
    r=RECEIPTS.c;q=select(*_fields()).where(r.owner_uid==owner)
    if 'before' in params:
        anchor=_by_uid(db,owner,research._uid(params['before']))
        if anchor is None:raise research.ResearchNotFound()
        q=q.where(tuple_(r.created_at,r.id)<tuple_(anchor['created_at'],anchor['id']))
    rows=db.execute(q.order_by(r.created_at.desc(),r.id.desc()).limit(PAGE+1)).mappings().all()
    return {'items':[_receipt(db,owner,row) for row in rows[:PAGE]],'before':str(rows[PAGE-1]['id']) if len(rows)>PAGE else None}
