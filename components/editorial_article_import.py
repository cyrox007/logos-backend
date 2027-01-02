"""Owner-scoped bounded staging, using the existing media and first-save services."""
import json
import re
from hashlib import sha256
from html import escape
from html.parser import HTMLParser
from unicodedata import category, normalize
from urllib.parse import quote
from uuid import UUID

from sqlalchemy import text

from components.editorial_drafts import (_ReadingHtml, _creation_uid, _draft_content,
    _draft_title, _publication_slug, _required_category, create_initial_draft,
    _flow_edges)
from components.editorial_media import (MAX_IMAGE_BYTES, MAX_LIBRARY_BYTES,
    media_reference_guard, prepare_editor_image, store_editor_image, private_media_bytes)

_KEY = re.compile(r'[a-z0-9][a-z0-9_-]{0,63}')
_SHA = re.compile(r'[0-9a-f]{64}')
_PREFIX = '/api/editor/import-media/'
_MIMES = {'image/png', 'image/jpeg', 'image/webp'}
_MAX_IMAGES = 48
_MAX_SESSIONS = 64
_MAX_CANCELLATIONS = 1024
_MAX_OWNER_CANCELLATIONS = 128


class ImportError(ValueError):
    def __init__(self, code='import_invalid', reason=None):
        self.code = code
        self.reason = reason
        super().__init__(code)


def _require(condition, code='import_invalid'):
    if not condition:
        raise ImportError(code)


class _ImportSource(HTMLParser):
    """Reject unsafe/ambiguous input, preserve non-image source byte for byte."""
    def __init__(self, source):
        super().__init__(convert_charrefs=True)
        self.source = source
        self.offsets = [0]
        for match in re.finditer('\n', source):
            self.offsets.append(match.end())
        self.stack, self.images, self.ids, self.references = [], {}, set(), []
        self.feed(source)
        self.close()
        _require(not self.stack and all(target in self.ids for target in self.references))

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        _require(len(values) == len(attrs) and all(isinstance(v, str) for v in values.values()))
        if tag == 'img':
            _require(set(values) in ({'src', 'alt'}, {'src', 'alt', 'loading'}))
            src, alt = values['src'], values['alt']
            _require(src.startswith(_PREFIX) and len(alt) <= 300 and '\0' not in alt
                     and values.get('loading', 'lazy') == 'lazy')
            key = src[len(_PREFIX):]
            _require(_KEY.fullmatch(key) and key not in self.images and len(self.images) < _MAX_IMAGES)
            line, col = self.getpos()
            start = self.offsets[line-1] + col
            self.images[key] = (start, start + len(self.get_starttag_text()), alt)
            return
        _require(tag in _ReadingHtml.tags or tag in {'a', 'br'})
        for name, value in attrs:
            if name == 'id':
                _require(tag in {'p','h2','h3','h4','h5','h6','li'} and _ReadingHtml._anchor(value)
                         and value not in self.ids)
                self.ids.add(value)
            elif name == 'href':
                _require(tag == 'a')
                if value.startswith('#'):
                    _require(_ReadingHtml._reading_href(value))
                    self.references.append(value[1:])
                elif not _ReadingHtml._reading_href(value):
                    _require(values.get('data-logos-citation') == 'true' and _ReadingHtml._citation_href(value))
            elif name in {'data-logos-citation', 'rel'}:
                _require(tag == 'a' and values.get('data-logos-citation') == 'true'
                         and _ReadingHtml._citation_href(values.get('href'))
                         and (name != 'rel' or value == 'noopener noreferrer'))
            elif name == 'data-logos-block':
                _require((tag, value) in {('table','table'),('blockquote','callout'),('ol','flow'),('ol','flow-graph')})
            elif name == 'data-logos-edges':
                _require(tag == 'ol' and values.get('data-logos-block') == 'flow-graph' and _flow_edges(value))
            else:
                raise ImportError()
        _require(tag != 'a' or ('href' in values and 'a' not in self.stack))
        if tag != 'br':
            self.stack.append(tag)

    def handle_startendtag(self, tag, attrs):
        _require(tag in {'img','br'})
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        _require(self.stack and self.stack[-1] == tag)
        self.stack.pop()

    def handle_comment(self, data):
        raise ImportError()

    def handle_decl(self, decl):
        raise ImportError()

    def handle_pi(self, data):
        raise ImportError()

    def unknown_decl(self, data):
        raise ImportError()

    def mapped(self, ids):
        _require(set(ids) == set(self.images))
        result = self.source
        for key, (start, end, alt) in sorted(self.images.items(), key=lambda pair: pair[1][0], reverse=True):
            result = result[:start] + f'<img data-logos-editor-image="{ids[key]}" alt="{escape(alt, quote=True)}">' + result[end:]
        return _draft_content(result)


def _manifest(payload):
    fields={'uid','slug','title','category_id','content','images'}
    _require(isinstance(payload,dict) and set(payload) in (fields,fields|{'origin','origin_preview_token'}))
    if 'origin' in payload:
        _require(isinstance(payload['origin_preview_token'],str) and _SHA.fullmatch(payload['origin_preview_token']))
    uid = _creation_uid(payload['uid'])
    _publication_slug(payload['slug']); _draft_title(payload['title'])
    content = _draft_content(payload['content'])
    _require(isinstance(payload['category_id'], str))
    rows = payload['images']
    _require(isinstance(rows, list) and len(rows) <= _MAX_IMAGES)
    images = {}
    for row in rows:
        _require(isinstance(row, dict) and set(row) == {'key','name','mime_type','size_bytes','sha256'})
        key, name, mime, size, digest = (row[k] for k in ('key','name','mime_type','size_bytes','sha256'))
        _require(isinstance(key, str) and _KEY.fullmatch(key) and key not in images
                 and isinstance(name, str) and 1 <= len(name) <= 150 and name not in {'.','..'}
                 and name == normalize('NFC', name).strip() and not any(c in '/\\' or category(c).startswith('C') for c in name)
                 and isinstance(mime, str) and mime in _MIMES and type(size) is int and 1 <= size <= MAX_IMAGE_BYTES
                 and isinstance(digest, str) and _SHA.fullmatch(digest))
        images[key] = row
    _require(sum(row['size_bytes'] for row in rows) <= MAX_LIBRARY_BYTES)
    parser = _ImportSource(content)
    _require(set(parser.images) == set(images))
    # Account for longer definitive image UUID markup before accepting files.
    parser.mapped({key: UUID(int=0) for key in images})
    digest = sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',',':'), allow_nan=False).encode()).hexdigest()
    return uid, images, parser, digest


def _lock(db):
    media_reference_guard(db)
    db.execute(text('DELETE FROM editor_article_imports WHERE expires_at <= now()'))
    db.execute(text('DELETE FROM editor_article_import_cancellations WHERE expires_at <= now()'))


def _cancelled(db, owner, uid):
    return db.scalar(text('SELECT EXISTS(SELECT 1 FROM editor_article_import_cancellations WHERE owner_uid=:owner AND import_id=:id)'), {'owner':owner,'id':uid})


def _cancellation_capacity(db, owner):
    # Every active import reserves one cancellation slot. An explicit exit
    # from pending therefore cannot be crowded out by absent-UID requests.
    total = db.scalar(text("SELECT (SELECT count(*) FROM editor_article_import_cancellations)+(SELECT count(*) FROM editor_article_imports WHERE NOT completed)"))
    own = db.scalar(text("SELECT (SELECT count(*) FROM editor_article_import_cancellations WHERE owner_uid=:owner)+(SELECT count(*) FROM editor_article_imports WHERE owner_uid=:owner AND NOT completed)"), {'owner':owner})
    _require(total < _MAX_CANCELLATIONS and own < _MAX_OWNER_CANCELLATIONS, 'import_conflict')


def _record_cancel(db, owner, uid):
    db.execute(text("INSERT INTO editor_article_import_cancellations(owner_uid,import_id,expires_at) VALUES(:owner,:id,now()+interval '24 hours') ON CONFLICT DO NOTHING"), {'owner':owner,'id':uid})


def _row(db, uid, owner):
    row = db.execute(text('SELECT * FROM editor_article_imports WHERE id=:id AND owner_uid=:owner FOR UPDATE'),
                     {'id':uid,'owner':owner}).mappings().one_or_none()
    _require(row is not None, 'import_not_found')
    return row


def _state(db, row):
    images = db.execute(text('SELECT key, normalized_sha256, normalized_bytes, asset_id FROM editor_article_import_images WHERE import_id=:id ORDER BY key'), {'id':row['id']}).mappings().all()
    found = {r['key']: {k:(str(v) if k == 'asset_id' else v) for k,v in r.items() if v is not None} for r in images}
    keys = list(found) if row['completed'] else [r['key'] for r in row['payload']['images']]
    result = {'uid':str(row['id']), 'status':'completed' if row['completed'] else 'uploading',
              'images':[dict(found[key], status='uploaded') if key in found else {'key':key,'status':'pending'} for key in keys]}
    if row['completed']:
        result.update(publication_id=str(row['id']), version=1)
        source=db.execute(text("SELECT source_sha256 FROM research_article_import_origins WHERE publication_id=:id AND owner_uid=:owner AND source_format='docx'"),
            {'id':row['id'],'owner':row['owner_uid']}).scalar_one_or_none()
        if source is not None:result.update(docx_ready=True,docx_sha256=source)
    else:
        origin=(row['payload'] or {}).get('origin') or {}
        if origin.get('format')=='docx':
            from components import editorial_article_docx as docx
            ready=docx.ready(db,row['id'],origin)
            result.update(docx_ready=ready,docx_sha256=origin['source_sha256'] if ready else None)
    return result


def origin_preview(db,owner,payload):
    # Pure read-only preview; existing stage cleanup remains a mutation only.
    from components import editorial_article_origins as origins
    _require(isinstance(payload,dict) and set(payload)=={'uid','slug','title','category_id','content','images','origin'})
    _manifest({k:v for k,v in payload.items() if k!='origin'})
    prepared=origins.prepare(payload)
    value=origins.plan(db,owner,prepared)
    if value['state']=='new':
        _required_category(db,payload['category_id'])
    return value


def docx_preview(db,owner,raw):
    from components import editorial_article_docx as docx
    return docx.preview(db,owner,raw)


def docx_upload(db,owner,uid,raw):
    from components import editorial_article_docx as docx
    return docx.raw_stage(db,owner,uid,raw)


def docx_original(db,owner,uid):
    from components import editorial_article_docx as docx
    return docx.download(db,owner,uid)


def origin_original(db,owner,uid):
    from components import editorial_article_origins as origins
    return origins.get_original(db,owner,uid)


def begin(db, owner, payload):
    from components import editorial_article_origins as origins
    uid, _, _, digest = _manifest(payload)
    prepared=origins.prepare(payload) if 'origin' in payload else None
    _lock(db)
    _require(not _cancelled(db,owner,uid), 'import_cancelled')
    row = db.execute(text('SELECT * FROM editor_article_imports WHERE id=:id'), {'id':uid}).mappings().one_or_none()
    if row is not None:
        _require(row['owner_uid'] == owner, 'import_not_found')
        _require(row['request_hash'] == digest, 'import_conflict')
        return _state(db,row), False
    if prepared is not None:
        origins.require_new(db,owner,payload,prepared)
        origins.reserve(db,owner,prepared)
    _required_category(db, payload['category_id'])
    _cancellation_capacity(db,owner)
    _require(db.scalar(text('SELECT count(*) FROM editor_article_imports')) < _MAX_SESSIONS, 'import_conflict')
    _require(not db.scalar(text('SELECT EXISTS(SELECT 1 FROM editor_article_imports WHERE owner_uid=:owner AND NOT completed)'), {'owner':owner}), 'import_conflict')
    _require(not db.scalar(text('SELECT EXISTS(SELECT 1 FROM publications WHERE id=:id OR slug=:slug)'), {'id':uid,'slug':payload['slug']}), 'import_conflict')
    db.execute(text("INSERT INTO editor_article_imports(id,owner_uid,request_hash,payload,expires_at) VALUES(:id,:owner,:digest,CAST(:payload AS jsonb),now()+interval '24 hours')"),
               {'id':uid,'owner':owner,'digest':digest,'payload':json.dumps(payload,ensure_ascii=False)})
    return _state(db,_row(db,uid,owner)), True


def status(db, owner, uid):
    _lock(db)
    row = db.execute(text('SELECT * FROM editor_article_imports WHERE id=:id AND owner_uid=:owner FOR UPDATE'),
                     {'id':_creation_uid(uid),'owner':owner}).mappings().one_or_none()
    # Absence is returned after committing expiry cleanup, not by rolling it back.
    return _state(db,row) if row is not None else None


def current(db, owner):
    """Recover the only open import for this editor after local pointer loss."""
    _lock(db)
    row = db.execute(text('SELECT * FROM editor_article_imports WHERE owner_uid=:owner AND NOT completed FOR UPDATE'),
                     {'owner':owner}).mappings().one_or_none()
    if row is None:
        return None
    result = _state(db,row)
    result['expires_at'] = row['expires_at'].isoformat()
    result['fingerprint'] = row['request_hash']
    return result


def upload(db, owner, uid, key, raw, mime):
    _lock(db)
    row = _row(db, _creation_uid(uid), owner)
    _require(not row['completed'], 'import_conflict')
    manifest = {r['key']: r for r in row['payload']['images']}
    expected = manifest.get(key)
    _require(expected is not None and mime == expected['mime_type'] and len(raw) == expected['size_bytes']
             and sha256(raw).hexdigest() == expected['sha256'])
    existing = db.scalar(text('SELECT normalized_sha256 FROM editor_article_import_images WHERE import_id=:id AND key=:key'), {'id':row['id'],'key':key})
    if existing is None:
        _, _, _, data = prepare_editor_image(raw, mime, quote(expected['name'], safe=''))
        _require(private_media_bytes(db) + len(data) <= MAX_LIBRARY_BYTES, 'import_quota')
        db.execute(text('INSERT INTO editor_article_import_images(import_id,key,normalized_sha256,normalized_bytes,image_bytes) VALUES(:id,:key,:digest,:size,:data)'),
                   {'id':row['id'],'key':key,'digest':sha256(data).hexdigest(),'size':len(data),'data':data})
    return _state(db,row)


def complete(db, owner, uid):
    _lock(db)
    row = _row(db, _creation_uid(uid), owner)
    if row['completed']:
        return _state(db,row)
    payload = row['payload']
    _, manifest, parser, _ = _manifest(payload)
    from components import editorial_article_origins as origins
    prepared=origins.prepare(payload) if 'origin' in payload else None
    if prepared is not None:
        origins.require_new(db,owner,payload,prepared)
    stored = db.execute(text('SELECT key, normalized_sha256, normalized_bytes FROM editor_article_import_images WHERE import_id=:id'), {'id':row['id']}).mappings().all()
    _require({r['key'] for r in stored} == set(manifest), 'import_incomplete')
    is_docx=prepared is not None and prepared['source_format']=='docx'
    if is_docx:
        from components import editorial_article_docx as docx
        docx.consume(db,row['id'],prepared,payload)
    # Move one bounded image at a time; rollback restores all staged bytes and
    # removes every newly created media asset if any validation/first save fails.
    ids = {}
    for item in stored:
        key = item['key']; expected = manifest[key]
        data = bytes(db.scalar(text('SELECT image_bytes FROM editor_article_import_images WHERE import_id=:id AND key=:key'), {'id':row['id'],'key':key}))
        _require(len(data) == item['normalized_bytes'] and sha256(data).hexdigest() == item['normalized_sha256'])
        db.execute(text('UPDATE editor_article_import_images SET image_bytes=NULL WHERE import_id=:id AND key=:key'), {'id':row['id'],'key':key})
        extension = {'image/png':'png','image/jpeg':'jpg','image/webp':'webp'}[expected['mime_type']]
        asset = store_editor_image(db,(expected['name'],extension,expected['mime_type'],data))
        ids[key] = asset['id']
        db.execute(text('UPDATE editor_article_import_images SET asset_id=:asset WHERE import_id=:id AND key=:key'), {'id':row['id'],'key':key,'asset':UUID(asset['id'])})
    result, created = create_initial_draft(db, uid=uid, slug=payload['slug'], title=payload['title'],
              category_id=payload['category_id'], content=parser.mapped(ids), owner_uid=owner)
    _require(created and result.version == 1 and result.published_version is None, 'import_conflict')
    if prepared is not None:
        # Keep raw source file hashes and exact normalized asset correspondence.
        bound=[dict(manifest[item['key']],normalized_sha256=item['normalized_sha256'],
                    normalized_bytes=item['normalized_bytes'],asset_id=str(ids[item['key']])) for item in sorted(stored,key=lambda i:i['key'])]
        origins.finish(db,owner,row['id'],prepared,bound)
        if is_docx:docx.remove_stage(db,row['id'])
    db.execute(text('UPDATE editor_article_imports SET completed=true,payload=NULL WHERE id=:id'), {'id':row['id']})
    return _state(db,_row(db,row['id'],owner))


def cancel(db, owner, uid):
    """Explicit terminal exit, even if a begin request has not committed yet.

    Return only owner facts. A foreign UUID is indistinguishable from an absent
    UUID: record cancellation of *this editor's* request, never modify foreign
    data. Publication identity remains authoritative after a receipt expires.
    """
    identity = _creation_uid(uid)
    _lock(db)
    own_publication = db.scalar(text('SELECT EXISTS(SELECT 1 FROM publications WHERE id=:id AND owner_uid=:owner)'), {'id':identity,'owner':owner})
    row = db.execute(text('SELECT id FROM editor_article_imports WHERE id=:id AND owner_uid=:owner AND NOT completed FOR UPDATE'),
                     {'id':identity,'owner':owner}).one_or_none()
    if row is not None:
        # Existing pending session reserves the tombstone slot. A separately
        # created own publication must not strand unrelated staging bytes.
        db.execute(text('DELETE FROM editor_article_imports WHERE id=:id AND owner_uid=:owner'), {'id':identity,'owner':owner})
        _record_cancel(db,owner,identity)
    if own_publication:
        return {'uid':uid,'status':'draft_exists','publication_id':uid}
    if row is None and not _cancelled(db,owner,identity):
        _cancellation_capacity(db,owner)
        _record_cancel(db,owner,identity)
    return {'uid':uid,'status':'cancelled'}


def discard(db, owner, uid):
    _lock(db)
    row = _row(db, _creation_uid(uid), owner)
    _require(not row['completed'], 'import_conflict')
    _require(cancel(db,owner,uid)['status']=='cancelled','import_conflict')
