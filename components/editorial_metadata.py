"""Editor-only registry; publication snapshots never dereference mutable records."""
import json
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from sqlalchemy import Integer, Uuid, column, insert, select, table, update

AUTHORS = table('editorial_authors', column('id', Uuid), column('name'), column('biography'), column('version', Integer))
SOURCES = table('editorial_sources', column('id', Uuid), column('description'), column('url'), column('archive_reference'), column('version', Integer))
REGISTRIES = {'authors': AUTHORS, 'sources': SOURCES}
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
    return {**row, 'id': str(row['id'])}


def list_registry(session, kind, before=None):
    registry = REGISTRIES[kind]
    q = select(registry).order_by(registry.c.id).limit(PAGE_SIZE + 1)
    if before is not None:
        q = q.where(registry.c.id > parse_id(before))
    rows = session.execute(q).mappings().all()
    items = [_payload(dict(row)) for row in rows[:PAGE_SIZE]]
    return {'items':items, 'next_before':items[-1]['id'] if len(rows) > PAGE_SIZE else None}


class RegistryConflict(ValueError):
    pass


def write_registry(session, kind, payload, identifier=None):
    registry = REGISTRIES[kind]
    fields = {'name','biography'} if kind == 'authors' else {'description','url','archive_reference'}
    if not isinstance(payload, dict) or set(payload) != fields | ({'expected_version'} if identifier else set()):
        raise ValueError('Некорректные поля справочника')
    values = ({'name':plain(payload['name'],255,required=True), 'biography':plain(payload['biography'],4000)} if kind == 'authors' else
        {'description':plain(payload['description'],1000,required=True), 'url':safe_url(payload['url']), 'archive_reference':plain(payload['archive_reference'],1000)})
    if identifier is None:
        row = session.execute(insert(registry).values(id=uuid4(), version=1, **values).returning(*registry.c)).mappings().one()
    else:
        uid = parse_id(identifier)
        version = payload['expected_version']
        if type(version) is not int or not 1 <= version < 2147483647:
            raise ValueError('Некорректная версия')
        row = session.execute(update(registry).where(registry.c.id == uid, registry.c.version == version)
            .values(version=version+1, **values).returning(*registry.c)).mappings().one_or_none()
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
    rows = session.execute(select(registry).where(registry.c.id.in_(requested))).mappings().all() if requested else []
    result = {uid:previous[uid] for uid in ids if uid in previous and uid not in requested}
    for row in rows:
        if str(row['id']) in refresh and row['version'] != refresh[str(row['id'])]:
            raise RegistryConflict('Запись справочника уже изменена')
        result[row['id']] = {k:v for k,v in _payload(dict(row)).items() if k != 'version'}
    if len(result) != len(ids):
        raise ValueError('Запись справочника не найдена')
    return [result[uid] for uid in ids]


def snapshot_metadata(session, payload, current=None, publication_id=None):
    required = {'author_ids','abstract','keywords','source_ids'}
    if not isinstance(payload, dict) or not required <= payload.keys() <= required | {'author_refresh','source_refresh','relationships'}:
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
    return result
