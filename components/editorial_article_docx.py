"""Strict, bounded, authenticated DOCX source parsing for the existing L07 stage."""
from hashlib import sha256
import json
from pathlib import PurePosixPath
from sqlalchemy import text
from components.editorial_article_origins import digest,require,DOCX_MAX_BYTES
DOCX_MIME='application/vnd.openxmlformats-officedocument.wordprocessingml.document'
MAX_MANIFEST=2*1024*1024


def convert(db,raw,target="publication-draft"):
    # Existing M13.3 exact parser: no external relationship fetch or XML DTD,
    # only one declared OOXML layer, explicit unsupported structure.
    from tools.prepare_private_docx import Converter,read_archive,DocxDiagnostic
    require(target in ('publication-draft','note') and 0<len(raw)<=DOCX_MAX_BYTES)
    require(db.scalar(text('SELECT pg_try_advisory_xact_lock(485921,1354)')),'import_docx_busy')
    try:
        html,manifest=Converter(read_archive(raw),target).convert()
    except DocxDiagnostic as exc:
        # Only the parser's fixed documented diagnostic code; no XML path,
        # exception text, URLs, source content or identifier.
        from components.editorial_article_import import ImportError
        raise ImportError('import_docx_unsupported',reason=exc.reason) from None
    if target=='note' and (manifest['media'] or manifest['image_refs']):
        from components.editorial_article_import import ImportError
        raise ImportError('import_docx_unsupported',reason='note_images_unsupported')
    require(len(json.dumps(manifest,ensure_ascii=False,sort_keys=True).encode())<=MAX_MANIFEST)
    return {'source_sha256':sha256(raw).hexdigest(),'original_size':len(raw),'canonical_sha256':sha256(html.encode()).hexdigest(),
            'conversion_sha256':digest(manifest),'canonical_html':html,'manifest':manifest}


def match(payload,report):
    origin=payload['origin']
    require(origin.get('format')=='docx' and all(origin.get(key)==report[key] for key in
            ('source_sha256','original_size','canonical_sha256','conversion_sha256'))
            and payload['content']==report['canonical_html'])
    expected={row['key']:row for row in payload['images']}
    actual={row['key']:row for row in report['manifest']['image_refs']}
    require(set(expected)==set(actual))
    for key,row in actual.items():
        want=expected[key]
        require(want['sha256']==row['sha256'] and want['size_bytes']==row['size'] and want['mime_type']==row['mime']
                and want['name']==PurePosixPath(row['path']).name)
    return {'sha256':report['canonical_sha256'],'conversion_sha256':report['conversion_sha256'],'manifest':report['manifest']}


def preview(db,owner,raw):
    # No staging, cleanup, receipt, external fetch or publication.
    return convert(db,raw)


def raw_stage(db,owner,uid,raw):
    from components.editorial_article_import import _lock,_row,_state,_creation_uid
    identity=_creation_uid(uid)
    # Reject foreign/expired/non-DOCX stage before expensive parsing. Recheck
    # the exact frozen request under the normal L07 lock after conversion.
    row=db.execute(text("""SELECT payload,request_hash FROM editor_article_imports
        WHERE id=:id AND owner_uid=:owner AND NOT completed AND expires_at>now()"""),{'id':identity,'owner':owner}).mappings().one_or_none()
    require(row is not None,'import_not_found')
    payload=row['payload']; origin=payload.get('origin') or {}
    require(origin.get('format')=='docx' and origin['original_size']==len(raw) and origin['source_sha256']==sha256(raw).hexdigest())
    prior=db.execute(text('SELECT source_sha256,original_size FROM editor_article_import_docx WHERE import_id=:id'),{'id':identity}).mappings().one_or_none()
    validated=None
    if prior is None:
        validated=match(payload,convert(db,raw))
    _lock(db)
    saved=_row(db,identity,owner)
    require(not saved['completed'] and saved['request_hash']==row['request_hash'],'import_conflict')
    prior=db.execute(text('SELECT source_sha256,original_size FROM editor_article_import_docx WHERE import_id=:id'),{'id':identity}).mappings().one_or_none()
    if prior is None:
        require(validated is not None,'import_conflict')
        db.execute(text("""INSERT INTO editor_article_import_docx(import_id,source_sha256,original_size,original,conversion_manifest)
            VALUES(:id,:sha,:size,:raw,CAST(:manifest AS jsonb))"""),{'id':identity,'sha':origin['source_sha256'],'size':len(raw),'raw':bytes(raw),
                'manifest':json.dumps(validated,ensure_ascii=False,separators=(',',':'))})
    else:
        require(prior['source_sha256']==origin['source_sha256'] and prior['original_size']==len(raw),'import_conflict')
    return _state(db,saved)


def ready(db,import_id,origin):
    row=db.execute(text('SELECT source_sha256,original_size FROM editor_article_import_docx WHERE import_id=:id'),{'id':import_id}).mappings().one_or_none()
    if row is None:return False
    require(row['source_sha256']==origin['source_sha256'] and row['original_size']==origin['original_size'],'import_conflict')
    return True


def consume(db,import_id,prepared,payload):
    # No expensive reparse while holding media lock. Immutable validated
    # stage contains exact raw/manifest and the original frozen request.
    row=db.execute(text('SELECT source_sha256,original_size,original,conversion_manifest FROM editor_article_import_docx WHERE import_id=:id'),{'id':import_id}).mappings().one_or_none()
    require(row is not None,'import_docx_incomplete')
    raw=bytes(row['original']); origin=payload['origin'];manifest=row['conversion_manifest']
    require(len(raw)==origin['original_size']==row['original_size'] and sha256(raw).hexdigest()==origin['source_sha256']==row['source_sha256']
            and manifest['sha256']==origin['canonical_sha256'] and manifest['conversion_sha256']==origin['conversion_sha256']
            and digest(manifest['manifest'])==origin['conversion_sha256'],'import_conflict')
    prepared['original']=raw;prepared['conversion_manifest']=manifest


def remove_stage(db,import_id):
    db.execute(text('DELETE FROM editor_article_import_docx WHERE import_id=:id'),{'id':import_id})


def download(db,owner,uid):
    from components.editorial_article_origins import _current
    from components.editorial_drafts import _creation_uid
    publication=_creation_uid(uid)
    require(_current(db,owner,publication) is not None,'import_not_found')
    row=db.execute(text("""SELECT original,original_size,source_sha256 FROM research_article_import_origins
       WHERE publication_id=:id AND owner_uid=:owner AND source_format='docx'"""),{'id':publication,'owner':owner}).mappings().one_or_none()
    require(row is not None,'import_not_found')
    raw=bytes(row['original'])
    require(len(raw)==row['original_size'] and sha256(raw).hexdigest()==row['source_sha256'],'import_conflict')
    return raw,row['source_sha256'],str(publication)
