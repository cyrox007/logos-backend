"""Narrow external draft service: existing editorial storage, never publication."""
from hashlib import sha256
import json
from uuid import UUID
from sqlalchemy import text
from components.auth.external_grants import finish
from components.editorial_drafts import (
    read_draft, save_draft, create_initial_draft, DraftNotFound, DraftCreationConflict,
    DraftConflict, _draft_content, _draft_title, _creation_uid,
)
from components.editorial_article_import import _ImportSource
from components.editorial_categories import list_categories
from components.site_settings import get_setting


class ExternalDraftUnsupported(ValueError):
    pass


def _uid(value):
    try:
        uid = UUID(value)
        if str(uid) != value:
            raise ValueError
        return uid
    except (ValueError,TypeError,AttributeError):
        raise DraftNotFound('Черновик не найден') from None


def _text_only(content):
    # Existing direct-import strict grammar is a subset of editor HTML. No
    # raw external HTML, no images, media identifiers or accidental DOM repair.
    content = _draft_content(content)
    parser = _ImportSource(content)
    if parser.images:
        raise ExternalDraftUnsupported
    return content


def _own_draft(db, principal, uid):
    # Even administrators' external grants only see their own never-published draft.
    owner = db.scalar(text('SELECT owner_uid FROM publications WHERE id=:id FOR UPDATE'), {'id': uid})
    if owner != principal.uid:
        raise DraftNotFound('Черновик не найден')
    current = read_draft(db, uid)
    if current.status != 'draft' or current.published_version is not None:
        raise DraftNotFound('Черновик не найден')
    if current.cover_asset_id is not None:
        raise ExternalDraftUnsupported
    try:
        _text_only(current.content)
    except ValueError:
        raise ExternalDraftUnsupported from None
    reading_context=(current.metadata or {}).get('reading_context') or {}
    if reading_context.get('attachments'):
        raise ExternalDraftUnsupported
    return current


def _view(result):
    return {'publication_id': str(result.publication_id), 'version':result.version,
            'state_version':result.state_version,'title':result.title,'content':result.content,
            'category_id':str(result.category_id) if result.category_id else None,'status':'draft'}


def site_info(db, principal):
    value = {'site_key':'logos','site_name':get_setting(db,'site_name'), 'client':'sites-personal',
             'mode':principal.mode,'expires_at':principal.expires_at.isoformat(),
             'actions':['get_site_info','list_categories','get_draft'] + (['create_draft','update_draft'] if principal.mode=='drafts' else [])}
    finish(db, principal, 'site_info')
    return value


def categories(db, principal):
    items = [{k:row[k] for k in ('id','title','slug','parent_id','is_visible')} for row in list_categories(db)]
    finish(db, principal, 'category_list')
    return {'items':items}


def get_draft(db, principal, raw_uid):
    current = _own_draft(db, principal, _uid(raw_uid))
    finish(db, principal, 'draft_read', current.publication_id)
    return _view(current)


def new_draft(db, principal, payload):
    if not isinstance(payload,dict) or set(payload) != {'uid','slug','title','content','category_id'}:
        raise ValueError
    if not isinstance(payload['category_id'],str):
        raise ValueError
    _text_only(payload['content'])
    draft, created = create_initial_draft(db, owner_uid=principal.uid, **payload)
    draft = _own_draft(db, principal,draft.publication_id)
    finish(db,principal,'draft_create' if created else 'draft_create_replay',draft.publication_id)
    return _view(draft),created


def update_draft(db,principal,raw_uid,payload):
    if not isinstance(payload,dict) or set(payload) != {'request_id','expected_version','expected_state_version','title','content','category_id'}:
        raise ValueError
    request_id = _creation_uid(payload['request_id'])
    expected,state = payload['expected_version'],payload['expected_state_version']
    if type(expected) is not int or expected<0 or type(state) is not int or state<0 or not isinstance(payload['category_id'],str):
        raise ValueError
    title,content = _draft_title(payload['title']),_text_only(payload['content'])
    uid = _uid(raw_uid)
    current = _own_draft(db,principal,uid)
    digest = sha256(json.dumps(payload,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()
    previous = db.execute(text('''SELECT publication_id,request_hash,version,state_version FROM editor_external_audit
        WHERE grant_id=:grant AND request_id=:request'''), {'grant':principal.grant_id,'request':request_id}).mappings().one_or_none()
    if previous is not None:
        if previous['publication_id'] != uid or previous['request_hash'] != digest:
            raise DraftCreationConflict
        if previous['version'] != current.version or previous['state_version'] != current.state_version:
            raise DraftConflict(current.version)
        finish(db,principal,'draft_update_replay',uid)
        return _view(current)
    if current.version != expected or current.state_version != state:
        raise DraftConflict(current.version)
    result = save_draft(db,uid,expected_version=expected,editor_uid=principal.uid,title=title,content=content,
                        category_id=payload['category_id'])
    finish(db,principal,'draft_update',uid,request_id=request_id,request_hash=digest,version=result.version,state_version=result.state_version)
    return _view(result)
