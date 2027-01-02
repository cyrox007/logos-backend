"""Editor-only registry; publication snapshots never dereference mutable records."""
import json
from datetime import date
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from sqlalchemy import Boolean, Integer, Uuid, column, insert, select, table, update

AUTHORS = table('editorial_authors', column('id', Uuid), column('name'), column('biography'), column('version', Integer))
SOURCES = table('editorial_sources', column('id', Uuid), column('description'), column('url'), column('archive_reference'), column('version', Integer),column('author_id',Uuid),column('work_title'),column('edition'),column('scope'),column('owner_uid',Uuid))
SOURCE_FIELDS=('id','description','url','archive_reference','version','author_id','work_title','edition')
PUBLIC_SNAPSHOT_FIELDS={'editorial_authors':('id','name','biography'),'editorial_sources':tuple(k for k in SOURCE_FIELDS if k!='version'),'editorial_works':('id','title','kind','year','genre','creators','characters','questions')}
def _registry_columns(registry):
    return [registry.c[k] for k in SOURCE_FIELDS] if registry is SOURCES else list(registry.c)

def _shared(registry):
    return (registry.c.scope=='shared',) if registry is SOURCES else ()

PUBLICATION_TYPES = table('editorial_publication_types', column('id', Uuid), column('name'), column('review_date_applicable', Boolean), column('version', Integer))
REGISTRIES = {'authors': AUTHORS, 'sources': SOURCES, 'publication-types': PUBLICATION_TYPES, 'collections': None, 'works':None}
PAGE_SIZE = 50
# Shared UTF-8 limit for serialized lifecycle metadata; raw HTTP envelope
# is subject to the same limit, including escaping, keys and version fields.
MAX_METADATA_BYTES = 256 * 1024


def plain(value, limit, *, required=False):
    if not isinstance(value, str):
        raise ValueError('Ожидается текст')
    value = value.strip()
    if len(value) > limit or (required and not value) or any(ord(c) < 32 and c not in '\n\t' for c in value):
        raise ValueError('Некорректный текст')
    value.encode('utf-8')
    return value


def safe_url(value):
    value = plain(value, 2048)
    if not value:
        return ''
    if any(c.isspace() or c == '\\' for c in value):
        raise ValueError('Некорректная ссылка')
    p = urlsplit(value)
    if p.scheme not in {'http', 'https'} or not p.hostname or p.username or p.password:
        raise ValueError('Допустима только HTTP(S) ссылка без реквизитов доступа')
    _ = p.port
    return value


def parse_id(value):
    if not isinstance(value, str) or len(value) != 36:
        raise ValueError('Некорректный идентификатор')
    uid = UUID(value)
    if str(uid) != value:
        raise ValueError('Некорректный идентификатор')
    return uid


def _payload(row):
    return {key:str(value) if isinstance(value,UUID) else value for key,value in row.items()}


def list_registry(session, kind, before=None):
    if kind=='collections':
        from components.editorial_collections import COLLECTIONS
        registry=COLLECTIONS
    elif kind=='works':
        from components.editorial_reading_context import WORKS
        registry=WORKS
    else:
        registry = REGISTRIES[kind]
    q = select(*_registry_columns(registry)).where(*_shared(registry)).order_by(registry.c.id).limit(PAGE_SIZE + 1)
    if before is not None:
        q = q.where(registry.c.id > parse_id(before))
    rows = session.execute(q).mappings().all()
    items = [_payload(dict(row)) for row in rows[:PAGE_SIZE]]
    return {'items':items, 'next_before':items[-1]['id'] if len(rows) > PAGE_SIZE else None}


class RegistryConflict(ValueError):
    pass


def write_registry(session, kind, payload, identifier=None):
    if kind=='collections':
        from components.editorial_collections import write_collection
        return write_collection(session,payload,identifier)
    if kind=='works':
        from components.editorial_reading_context import WORKS,work_fields
        registry=WORKS
    else:
        registry = REGISTRIES[kind]
    fields = {'name','biography'} if kind == 'authors' else {'name','review_date_applicable'} if kind == 'publication-types' else {'title','kind','year','genre','creators','characters','questions'} if kind=='works' else {'description','url','archive_reference'}
    mandatory=fields | ({'expected_version'} if identifier else set())
    optional={'author_id','work_title','edition'} if kind=='sources' else set()
    if not isinstance(payload, dict) or not mandatory <= set(payload) <= mandatory|optional or (set(payload)&optional and not optional<=set(payload)):
        raise ValueError('Некорректные поля справочника')
    if kind == 'works':
        values=work_fields(payload)
    elif kind == 'publication-types':
        if type(payload['review_date_applicable']) is not bool:
            raise ValueError('Укажите применимость даты проверки')
        values = {'name':plain(payload['name'],100,required=True), 'review_date_applicable':payload['review_date_applicable']}
    else:
        values = ({'name':plain(payload['name'],255,required=True), 'biography':plain(payload['biography'],4000)} if kind == 'authors' else
            {'description':plain(payload['description'],1000,required=True), 'url':safe_url(payload['url']), 'archive_reference':plain(payload['archive_reference'],1000)})
    if kind=='sources' and 'author_id' in payload:
        author=payload['author_id']
        if author is not None:
            author=parse_id(author)
            if session.scalar(select(AUTHORS.c.id).where(AUTHORS.c.id==author)) is None:raise ValueError('Автор не найден')
        values.update(author_id=author,work_title=plain(payload['work_title'],500),edition=plain(payload['edition'],1000))
    if identifier is None:
        row = session.execute(insert(registry).values(id=uuid4(), version=1, **values).returning(*_registry_columns(registry))).mappings().one()
    else:
        uid = parse_id(identifier)
        version = payload['expected_version']
        if type(version) is not int or not 1 <= version < 2147483647:
            raise ValueError('Некорректная версия')
        row = session.execute(update(registry).where(registry.c.id == uid, registry.c.version == version, *_shared(registry))
            .values(version=version+1, **values).returning(*_registry_columns(registry))).mappings().one_or_none()
        if row is None:
            raise RegistryConflict('Запись уже изменена или отсутствует')
    return _payload(dict(row))


def _ordered_snapshots(session, registry, values, limit, current=(), refresh=None):
    if not isinstance(values, list) or len(values) > limit:
        raise ValueError('Слишком много записей')
    ids = [parse_id(value) for value in values]
    if len(ids) != len(set(ids)):
        raise ValueError('Повторяющаяся запись')
    refresh = {} if refresh is None else refresh
    if not isinstance(refresh, dict) or any(type(v) is not int or v < 1 for v in refresh.values()) or set(refresh) - set(values):
        raise ValueError('Некорректное обновление снимка')
    previous = {parse_id(row['id']):row for row in current}
    requested = [uid for uid in ids if uid not in previous or str(uid) in refresh]
    rows = session.execute(select(*_registry_columns(registry)).where(registry.c.id.in_(requested),*_shared(registry))).mappings().all() if requested else []
    result = {uid:previous[uid] for uid in ids if uid in previous and uid not in requested}
    for row in rows:
        if str(row['id']) in refresh and row['version'] != refresh[str(row['id'])]:
            raise RegistryConflict('Запись справочника уже изменена')
        result[row['id']] = {k:v for k,v in _payload(dict(row)).items() if k in PUBLIC_SNAPSHOT_FIELDS[registry.name]}
        if registry is SOURCES:
            snapshot=result[row['id']]
            if row.get('author_id'):
                author=session.execute(select(AUTHORS).where(AUTHORS.c.id==row['author_id'])).mappings().one()
                snapshot['work_author']={k:v for k,v in _payload(dict(author)).items() if k!='version'}
            for key in ('author_id','work_title','edition'):
                if not snapshot.get(key):snapshot.pop(key,None)
    if len(result) != len(ids):
        raise ValueError('Запись справочника не найдена')
    return [result[uid] for uid in ids]


def snapshot_metadata(session, payload, current=None, publication_id=None):
    required = {'author_ids','abstract','keywords','source_ids'}
    if not isinstance(payload, dict) or not required <= payload.keys() <= required | {'author_refresh','source_refresh','relationships','additional_category_ids','classification','reading_context'}:
        raise ValueError('Некорректные метаданные')
    if len(json.dumps(payload, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')) > MAX_METADATA_BYTES:
        raise ValueError('Превышен допустимый объём метаданных в UTF-8')
    keywords = payload['keywords']
    if not isinstance(keywords, list) or len(keywords) > 24:
        raise ValueError('Слишком много ключевых слов')
    keywords = [plain(word,80,required=True) for word in keywords]
    if len({word.casefold() for word in keywords}) != len(keywords):
        raise ValueError('Повторяющееся ключевое слово')
    result = {'authors':_ordered_snapshots(session, AUTHORS,payload['author_ids'],12,(current or {}).get('authors',()),payload.get('author_refresh')),
        'abstract':plain(payload['abstract'],2000), 'keywords':keywords,
        'bibliography':_ordered_snapshots(session,SOURCES,payload['source_ids'],80,(current or {}).get('bibliography',()),payload.get('source_refresh'))}
    if 'relationships' in payload:
        from components.editorial_relationships import snapshot_relationships
        result['relationships'] = snapshot_relationships(session, payload['relationships'], (current or {}).get('relationships'), publication_id)
    elif current and 'relationships' in current:
        result['relationships'] = current['relationships']
    if 'additional_category_ids' in payload:
        from components.editorial_drafts import CATEGORY
        values=payload['additional_category_ids']
        if not isinstance(values,list) or len(values)>24:
            raise ValueError('Не более 24 дополнительных рубрик')
        ids=[parse_id(value) for value in values]
        if len(set(ids))!=len(ids):
            raise ValueError('Рубрика повторяется')
        rows=set(session.scalars(select(CATEGORY.c.id).where(CATEGORY.c.id.in_(ids)).with_for_update(read=True,key_share=True))) if ids else set()
        if rows!=set(ids):
            raise ValueError('Рубрика не найдена')
        result['additional_category_ids']=[str(uid) for uid in ids]
    elif current and 'additional_category_ids' in current:
        result['additional_category_ids']=current['additional_category_ids']
    if 'classification' in payload:
        result['classification']=snapshot_classification(session,payload['classification'],(current or {}).get('classification'),result['bibliography'])
    elif current and 'classification' in current:
        previous=current['classification']
        if previous.get('origin_source_id') and not any(row['id']==previous['origin_source_id'] for row in result['bibliography']):
            raise ValueError('Сначала измените источник происхождения')
        result['classification']=previous
    if 'reading_context' in payload:
        from components.editorial_reading_context import snapshot_context
        result['reading_context']=snapshot_context(session,payload['reading_context'],(current or {}).get('reading_context'),result['bibliography'])
    elif current and 'reading_context' in current:
        old=current['reading_context'];valid={row['id']:row for row in result['bibliography']}
        if any(row.get('source_id') and row['source_id'] not in valid for row in old.get('scripture',[])+old.get('patristic',[])) or any(not valid[row['source_id']].get('work_title') or not valid[row['source_id']].get('author_id') for row in old.get('patristic',[])):
            raise ValueError('Сначала измените связанные цитаты')
        result['reading_context']=old
    return result


def snapshot_classification(session,payload,current,bibliography):
    if not isinstance(payload,dict) or set(payload)!={'publication_type_id','origin','origin_source_id','checked_on'}:
        raise ValueError('Некорректный тип или происхождение')
    raw=payload['publication_type_id']
    publication_type=None
    if raw is not None:
        uid=parse_id(raw)
        previous=(current or {}).get('publication_type')
        if previous and previous['id']==raw:
            publication_type=previous
        else:
            row=session.execute(select(PUBLICATION_TYPES).where(PUBLICATION_TYPES.c.id==uid)).mappings().one_or_none()
            if row is None:
                raise ValueError('Тип материала не найден')
            publication_type={k:v for k,v in _payload(dict(row)).items() if k!='version'}
    origin=payload['origin']
    if origin not in ('unspecified','author','archive'):
        raise ValueError('Некорректное происхождение')
    source_id=payload['origin_source_id']
    if source_id is not None and (origin!='archive' or str(parse_id(source_id)) not in {row['id'] for row in bibliography}):
        raise ValueError('Выберите источник из библиографии архивного материала')
    checked=payload['checked_on']
    if checked is not None:
        if not publication_type or not publication_type['review_date_applicable'] or not isinstance(checked,str) or len(checked)!=10 or date.fromisoformat(checked).isoformat()!=checked:
            raise ValueError('Некорректная дата проверки актуальности')
    return {'publication_type':publication_type,'origin':origin,'origin_source_id':source_id,'checked_on':checked}
