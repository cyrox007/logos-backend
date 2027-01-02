"""M13.5.2: bounded origin receipts for initial L07 private draft only.

All mutation methods are called under the existing L07 media-reference lock,
inside the caller's authenticated editor transaction. No new transport/owner role.
"""
from hashlib import sha256
from html import escape
import json
import re
from sqlalchemy import DateTime,Integer,LargeBinary,Uuid,column,table,select,insert,text
from sqlalchemy.dialects.postgresql import JSONB

FIELDS={'provider','document_key','tab_key','logical_role','source_revision','format','original','source_sha256','canonical_sha256'}
IDENTITY=('provider','document_key','tab_key','logical_role')
MAX_BYTES=524288; MAX_OWNER_BYTES=8*1024*1024; MAX_TOTAL_BYTES=32*1024*1024
MAX_OWNER_RECEIPTS=32; MAX_TOTAL_RECEIPTS=128
SHA=re.compile(r'[0-9a-f]{64}')
KEY=re.compile(r'[A-Za-z0-9_.:-]+')
ORIGINS=table('research_article_import_origins',
    column('publication_id',Uuid),column('owner_uid',Uuid),column('provider'),column('document_key'),column('tab_key'),
    column('logical_role'),column('source_revision'),column('source_format'),column('source_sha256'),
    column('canonical_sha256'),column('request_hash'),column('original',LargeBinary),column('original_size',Integer),
    column('target_version',Integer),column('policy_version',Integer),column('conversion_manifest',JSONB),
    column('image_manifest',JSONB),column('created_at',DateTime(timezone=True)))


def require(condition,code='import_invalid'):
    if not condition:
        from components.editorial_article_import import ImportError
        raise ImportError(code)


def digest(value):
    return sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()


def prepare(payload):
    from components.editorial_markdown import convert_markdown
    source=payload.get('origin')
    require(isinstance(source,dict) and set(source)==FIELDS)
    provider=source['provider']
    require(provider in ('local','google_docs_export'))
    identity={name:source[name] for name in IDENTITY}
    for key in ('document_key','tab_key','logical_role','source_revision'):
        value=source[key]
        require(isinstance(value,str) and 1<=len(value)<=(80 if key=='logical_role' else 160) and KEY.fullmatch(value))
    raw=source['original'];fmt=source['format']
    require(isinstance(raw,str) and raw.strip() and '\0' not in raw and not any(0xd800<=ord(c)<=0xdfff for c in raw)
            and fmt in ('text','html','markdown'))
    original=raw.encode('utf-8')
    require(0<len(original)<=MAX_BYTES and isinstance(source['source_sha256'],str)
            and sha256(original).hexdigest()==source['source_sha256'])
    conversion=None;policy=1
    if fmt=='text':
        canonical='<p>'+escape(raw.replace('\r\n','\n').replace('\r','\n')).replace('\n','<br>')+'</p>'
    elif fmt=='markdown':
        canonical,conversion=convert_markdown(raw)
        policy=2
    else:
        canonical=raw
    require(isinstance(source['canonical_sha256'],str) and sha256(canonical.encode()).hexdigest()==source['canonical_sha256']
            and payload['content']==canonical and len(canonical.encode())<=MAX_BYTES)
    require(fmt=='html' or not payload['images'])
    fingerprint=digest({k:v for k,v in payload.items() if k not in ('uid','origin_preview_token')})
    return {'identity':identity,'source_revision':source['source_revision'],'source_format':fmt,
            'source_sha256':source['source_sha256'],'canonical_sha256':source['canonical_sha256'],'original':original,
            'original_size':len(original),'request_hash':fingerprint,'policy_version':policy,'conversion_manifest':conversion}


def _lookup(db,owner,prepared):
    columns=[c for c in ORIGINS.c if c.key not in ('original','conversion_manifest','image_manifest')]
    return db.execute(select(*columns).where(ORIGINS.c.owner_uid==owner,
        *(ORIGINS.c[k]==v for k,v in prepared['identity'].items()))).mappings().one_or_none()


def _current(db,owner,publication):
    # Current article ownership, not the historic importing actor alone.
    return db.execute(text("""SELECT id,draft_version,publication_state_version AS state_version,published_version,archived_at,is_published
        FROM publications WHERE id=:id AND owner_uid=:owner FOR SHARE"""),
        {'id':publication,'owner':owner}).mappings().one_or_none()


def plan(db,owner,prepared):
    row=_lookup(db,owner,prepared)
    value={'state':'new','reason':None,'publication_id':None,'target_version':None,'current_version':None,
           'current_state_version':None,'published_version':None,'archived':None,
           'source_sha256':prepared['source_sha256'],'canonical_sha256':prepared['canonical_sha256'],
           'source_revision':prepared['source_revision'],'source_format':prepared['source_format'],
           'original_size':prepared['original_size'],'policy_version':prepared['policy_version'],'request_fingerprint':prepared['request_hash']}
    if row is not None:
        current=_current(db,owner,row['publication_id'])
        if current is None:
            value.update(state='origin_conflict',reason='current_owner_changed')
        else:
            same=row['request_hash']==prepared['request_hash'] and row['source_revision']==prepared['source_revision']
            value.update(state='already_imported' if same else 'origin_conflict',
                reason=None if same else 'different_revision_or_payload',
                publication_id=str(row['publication_id']),target_version=row['target_version'],
                current_version=current['draft_version'],current_state_version=current['state_version'],
                published_version=current['published_version'],archived=current['archived_at'] is not None)
    value['preview_token']=digest({'owner':str(owner),'request_hash':prepared['request_hash'],
        'state':value['state'],'publication_id':value['publication_id']})
    return value


def require_new(db,owner,payload,prepared):
    value=plan(db,owner,prepared)
    require(value['state']=='new' and payload.get('origin_preview_token')==value['preview_token'],'import_conflict')


def reserve(db,owner,prepared):
    # The existing L07 media lock serializes both pending reservations and
    # completed origins. Expired sessions were already purged by _lock().
    args={'owner':owner}
    counts=db.execute(text("""SELECT
        (SELECT count(*) FROM research_article_import_origins)+(SELECT count(*) FROM editor_article_imports WHERE NOT completed AND payload ? 'origin') AS total_count,
        (SELECT count(*) FROM research_article_import_origins WHERE owner_uid=:owner)+(SELECT count(*) FROM editor_article_imports WHERE owner_uid=:owner AND NOT completed AND payload ? 'origin') AS own_count,
        (SELECT coalesce(sum(original_size),0) FROM research_article_import_origins)+
        (SELECT coalesce(sum(octet_length(payload->'origin'->>'original')),0) FROM editor_article_imports WHERE NOT completed AND payload ? 'origin') AS total_bytes,
        (SELECT coalesce(sum(original_size),0) FROM research_article_import_origins WHERE owner_uid=:owner)+
        (SELECT coalesce(sum(octet_length(payload->'origin'->>'original')),0) FROM editor_article_imports WHERE owner_uid=:owner AND NOT completed AND payload ? 'origin') AS own_bytes"""),args).mappings().one()
    require(counts['total_count']<MAX_TOTAL_RECEIPTS and counts['own_count']<MAX_OWNER_RECEIPTS
            and counts['total_bytes']+prepared['original_size']<=MAX_TOTAL_BYTES
            and counts['own_bytes']+prepared['original_size']<=MAX_OWNER_BYTES,'import_origin_quota')


def finish(db,owner,publication,prepared,images):
    # Caller created v1 via the existing first-save transaction; any refusal
    # rolls back the private draft, moved assets and this provenance together.
    value={key:item for key,item in prepared.items() if key!='identity'}
    value['conversion_manifest']=value['conversion_manifest'] if value['conversion_manifest'] else text('NULL')
    db.execute(insert(ORIGINS).values(publication_id=publication,owner_uid=owner,
        target_version=1,image_manifest=images,**prepared['identity'],**value))


def get_original(db,owner,uid):
    from components.editorial_drafts import _creation_uid
    publication=_creation_uid(uid)
    require(_current(db,owner,publication) is not None,'import_not_found')
    row=db.execute(select(ORIGINS.c.original,ORIGINS.c.original_size,ORIGINS.c.source_sha256,ORIGINS.c.source_format,
        ORIGINS.c.source_revision,ORIGINS.c.canonical_sha256,ORIGINS.c.request_hash).where(ORIGINS.c.publication_id==publication,
        ORIGINS.c.owner_uid==owner)).mappings().one_or_none()
    require(row is not None,'import_not_found')
    raw=bytes(row['original'])
    require(len(raw)==row['original_size'] and sha256(raw).hexdigest()==row['source_sha256'],'import_conflict')
    return {**{k:v for k,v in row.items() if k not in ('original','request_hash')},
        'original':raw.decode('utf-8'),'publication_id':str(publication),'target_version':1,'request_fingerprint':row['request_hash']}
