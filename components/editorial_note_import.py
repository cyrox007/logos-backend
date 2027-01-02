"""M13.1: local TXT/canonical HTML only, exact original and durable note identity."""
import json,re
from hashlib import sha256
from sqlalchemy import DateTime,Integer,Uuid,LargeBinary,column,table,select,insert,update,func,text
from components import editorial_notes as notes
from components.editorial_research import ResearchConflict,ResearchNotFound,_uid
from components.editorial_drafts import _creation_uid
from sqlalchemy.dialects.postgresql import JSONB
from components.editorial_markdown import convert_markdown, POLICY as MARKDOWN_POLICY
ORIGINS=table('research_note_import_origins',column('id',Uuid),column('owner_uid',Uuid),column('provider'),column('document_key'),column('tab_key'),column('logical_role'),column('note_id',Uuid),column('last_revision'),column('last_note_version',Integer),column('created_at',DateTime(timezone=True)))
RECEIPTS=table('research_note_import_receipts',column('id',Uuid),column('origin_id',Uuid),column('owner_uid',Uuid),column('note_id',Uuid),column('source_revision'),column('source_sha256'),column('request_hash'),column('source_format'),column('policy_version',Integer),column('original',LargeBinary),column('original_size',Integer),column('target_version',Integer),column('created_at',DateTime(timezone=True)),column('converted_sha256'),column('conversion_manifest',JSONB))
IDENTITY=('provider','document_key','tab_key','logical_role')
FIELDS=set(IDENTITY)|{'uid','source_revision','source_sha256','format','original','title','provenance_kind','provenance_detail'}
MAX_BYTES=131072; MAX_OWNER_BYTES=8*1024*1024; MAX_TOTAL_BYTES=64*1024*1024
MAX_OWNER_RECEIPTS=256; MAX_ORIGIN_RECEIPTS=32; MAX_TOTAL_RECEIPTS=2048; POLICY_VERSION=1

def digest(value):return sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()
def key(value,limit):
    if not isinstance(value,str) or not 1<=len(value)<=limit or not re.fullmatch(r'[A-Za-z0-9_.:-]+',value):raise ValueError()
    return value

def _prepare(payload):
    if not isinstance(payload,dict) or set(payload)!=FIELDS:raise ValueError()
    uid=_creation_uid(payload['uid']);provider=payload['provider']
    if provider not in ('local','google_docs_export'):raise ValueError()
    identity={name:key(payload[name],80 if name=='logical_role' else 160) if name!='provider' else provider for name in IDENTITY}
    revision=key(payload['source_revision'],160);source_sha=payload['source_sha256'];raw=payload['original']
    if not isinstance(raw,str) or not raw.strip() or len(raw)>MAX_BYTES or '\0' in raw or any(0xd800<=ord(c)<=0xdfff for c in raw):raise ValueError()
    original=raw.encode('utf-8')
    if len(original)>MAX_BYTES or not isinstance(source_sha,str) or sha256(original).hexdigest()!=source_sha:raise ValueError()
    source_format=payload['format'];conversion=None;converted=raw;policy=POLICY_VERSION
    if source_format=='markdown':
        converted,conversion=convert_markdown(raw);policy=MARKDOWN_POLICY
    fields={'title':payload['title'],'content':converted,'content_format':'html' if source_format=='markdown' else source_format,'provenance_kind':payload['provenance_kind'],'provenance_detail':payload['provenance_detail'],'observed_at':None}
    notes._check(fields)
    fingerprint=digest({'identity':identity,'revision':revision,'sha256':source_sha,'format':source_format,'title':fields['title'],'provenance_kind':fields['provenance_kind'],'provenance_detail':fields['provenance_detail'],'policy_version':policy,**({'converted_sha256':conversion['sha256']} if conversion else {})})
    return uid,identity,revision,source_sha,original,fields,fingerprint,source_format,policy,conversion

def _receipt_fields():return [c for c in RECEIPTS.c if c.key!='original']
def _origin(db,owner,identity,lock=False):
    q=select(ORIGINS).where(ORIGINS.c.owner_uid==owner,*(ORIGINS.c[k]==v for k,v in identity.items()))
    if lock:q=q.with_for_update()
    return db.execute(q).mappings().one_or_none()
def _receipt(db,owner,origin_id,revision):return db.execute(select(*_receipt_fields()).where(RECEIPTS.c.owner_uid==owner,RECEIPTS.c.origin_id==origin_id,RECEIPTS.c.source_revision==revision)).mappings().one_or_none()
def _by_uid(db,owner,uid):return db.execute(select(*_receipt_fields()).where(RECEIPTS.c.owner_uid==owner,RECEIPTS.c.id==uid)).mappings().one_or_none()
def _out_receipt(row,current):
    result={'receipt_id':str(row['id']),'note_id':str(row['note_id']),'source_revision':row['source_revision'],'source_sha256':row['source_sha256'],'source_format':row['source_format'],'original_size':row['original_size'],'target_version':row['target_version'],'current_version':current['version'],'current_status':current['status'],'policy_version':row['policy_version']}
    if row['source_format']=='markdown':result['conversion']=row['conversion_manifest']
    return result

def _plan(db,owner,prepared,lock=False):
    uid,identity,revision,source_sha,original,fields,fingerprint,source_format,policy,conversion=prepared
    mapped=_origin(db,owner,identity,lock);by_uid=_by_uid(db,owner,uid)
    if by_uid is not None and (by_uid['request_hash']!=fingerprint or mapped is None or by_uid['origin_id']!=mapped['id']):raise ResearchConflict()
    if mapped is None:state='new';current=None;prior=None;receipt=None
    else:
        current=notes._get(db,owner,str(mapped['note_id']),lock=lock);prior=mapped['last_note_version'];receipt=_receipt(db,owner,mapped['id'],revision)
        if receipt is not None:state='revision_conflict' if receipt['request_hash']!=fingerprint else 'already_imported'
        elif current['status']!='active' or current['version']!=prior or current['content_format']!=fields['content_format']:state='target_conflict'
        else:state='update'
    # Preview token binds exact requested source and target state, not authorization.
    token=digest({'owner':str(owner),'request_hash':fingerprint,'state':state,'origin_id':str(mapped['id']) if mapped else None,'applied_version':prior,'current_version':current['version'] if current else None,'current_status':current['status'] if current else None,'last_revision':mapped['last_revision'] if mapped else None})
    value={'state':state,'preview_token':token,'source_sha256':source_sha,'original_size':len(original),'format':source_format,'policy_version':policy,'note_id':str(mapped['note_id']) if mapped else None,'applied_version':prior,'current_version':current['version'] if current else None,'current_status':current['status'] if current else None,'receipt':_out_receipt(receipt,current) if state=='already_imported' else None}
    if conversion:value['conversion']={**conversion,'html':fields['content']}
    return value,mapped,current

def preview(db,owner,payload):return _plan(db,owner,_prepare(payload))[0]

def _reserve(db,owner,origin,amount):
    # Shared private original quota, independent of article/media storage.
    db.execute(text('SELECT pg_advisory_xact_lock(485921,1301)'))
    count,total=db.execute(select(func.count(),func.coalesce(func.sum(RECEIPTS.c.original_size),0))).one()
    own_count,own_total=db.execute(select(func.count(),func.coalesce(func.sum(RECEIPTS.c.original_size),0)).where(RECEIPTS.c.owner_uid==owner)).one()
    if count>=MAX_TOTAL_RECEIPTS or own_count>=MAX_OWNER_RECEIPTS or total+amount>MAX_TOTAL_BYTES or own_total+amount>MAX_OWNER_BYTES:raise ResearchConflict()
    if origin is not None and db.scalar(select(func.count()).select_from(RECEIPTS).where(RECEIPTS.c.origin_id==origin['id']))>=MAX_ORIGIN_RECEIPTS:raise ResearchConflict()

def commit(db,owner,payload):
    if not isinstance(payload,dict) or set(payload)!=FIELDS|{'preview_token'}:raise ValueError()
    token=payload['preview_token']
    if not isinstance(token,str) or not re.fullmatch(r'[0-9a-f]{64}',token):raise ValueError()
    prepared=_prepare({k:payload[k] for k in FIELDS});uid,identity,revision,source_sha,original,fields,fingerprint,source_format,policy,conversion=prepared
    value,mapped,current=_plan(db,owner,prepared,lock=True)
    if value['state']=='already_imported':return value['receipt'],False
    if value['state'] not in ('new','update') or value['preview_token']!=token:raise ResearchConflict()
    _reserve(db,owner,mapped,len(original))
    if db.scalar(select(RECEIPTS.c.id).where(RECEIPTS.c.id==uid)) is not None:raise ResearchConflict()
    if mapped is None:
        if db.scalar(select(notes.NOTES.c.id).where(notes.NOTES.c.id==uid)) is not None:raise ResearchConflict()
        saved,created=notes.create(db,owner,{'uid':str(uid),**fields})
        if not created:raise ResearchConflict()
        origin_id=uid;note_id=uid
        db.execute(insert(ORIGINS).values(id=origin_id,owner_uid=owner,note_id=note_id,last_revision=revision,last_note_version=saved['version'],**identity))
    else:
        origin_id=mapped['id'];note_id=mapped['note_id']
        saved=notes.change(db,owner,str(note_id),{'operation':'revise','expected_version':current['version'],'fields':fields})
        db.execute(update(ORIGINS).where(ORIGINS.c.id==origin_id,ORIGINS.c.owner_uid==owner).values(last_revision=revision,last_note_version=saved['version']))
    row=db.execute(insert(RECEIPTS).values(id=uid,origin_id=origin_id,owner_uid=owner,note_id=note_id,source_revision=revision,source_sha256=source_sha,request_hash=fingerprint,source_format=source_format,policy_version=policy,converted_sha256=conversion['sha256'] if conversion else None,conversion_manifest=conversion if conversion else text('NULL'),original=original,original_size=len(original),target_version=saved['version']).returning(*_receipt_fields())).mappings().one()
    return _out_receipt(row,saved),True

def get_receipt(db,owner,raw):
    row=_by_uid(db,owner,_uid(raw))
    if row is None:raise ResearchNotFound()
    return _out_receipt(row,notes._get(db,owner,str(row['note_id'])))

def original(db,owner,raw):
    row=db.execute(select(RECEIPTS.c.source_sha256,RECEIPTS.c.original,RECEIPTS.c.source_format,RECEIPTS.c.original_size).where(RECEIPTS.c.id==_uid(raw),RECEIPTS.c.owner_uid==owner)).mappings().one_or_none()
    if row is None:raise ResearchNotFound()
    data=bytes(row['original'])
    if len(data)!=row['original_size'] or sha256(data).hexdigest()!=row['source_sha256']:raise ResearchConflict()
    return {'source_sha256':row['source_sha256'],'source_format':row['source_format'],'original_size':row['original_size'],'original':data.decode('utf-8')}

def list_receipts(db,owner,params):
    if set(params)-{'before'}:raise ValueError()
    r=RECEIPTS.c;o=ORIGINS.c;n=notes.NOTES.c
    q=select(*_receipt_fields(),*(o[k] for k in IDENTITY),n.version.label('current_version'),n.status.label('current_status')).select_from(RECEIPTS.join(ORIGINS,r.origin_id==o.id).join(notes.NOTES,r.note_id==n.id)).where(r.owner_uid==owner,o.owner_uid==owner,n.owner_uid==owner)
    if 'before' in params:q=q.where(r.id>_uid(params['before']))
    rows=db.execute(q.order_by(r.id).limit(21)).mappings().all()
    return {'items':[{**_out_receipt(row,{'version':row['current_version'],'status':row['current_status']}),**{k:row[k] for k in IDENTITY}} for row in rows[:20]],'before':str(rows[19]['id']) if len(rows)>20 else None}
