"""Shared ordered collections/courses referencing canonical publications only."""
import re
from uuid import uuid4
from sqlalchemy import Boolean, Integer, Uuid, column, func, insert, select, table, update
from sqlalchemy.dialects.postgresql import JSONB
from components.editorial_metadata import plain, parse_id, RegistryConflict
from components.editorial_relationships import public_targets, PUB

COLLECTIONS=table('editorial_collections',column('id',Uuid),column('slug'),column('title'),column('description'),
    column('kind'),column('sort_order',Integer),column('is_visible',Boolean),column('sections',JSONB),column('version',Integer))
COLLECTION_LIMIT=100
SLUG=re.compile(r'[a-z0-9]+(?:-[a-z0-9]+)*')


def write_collection(db,payload,identifier=None):
    fields={'slug','title','description','kind','sort_order','is_visible','sections'}
    if not isinstance(payload,dict) or set(payload)!=fields|({'expected_version'} if identifier else set()):
        raise ValueError('Некорректная подборка')
    values={key:payload[key] for key in fields}
    slug=plain(values['slug'],100,required=True)
    if not SLUG.fullmatch(slug) or values['kind'] not in ('project','course') or type(values['sort_order']) is not int or not -10000<=values['sort_order']<=10000 or type(values['is_visible']) is not bool:
        raise ValueError('Некорректные параметры подборки')
    values.update(slug=slug,title=plain(values['title'],200,required=True),description=plain(values['description'],4000))
    sections=values['sections']
    if not isinstance(sections,list) or len(sections)>20:
        raise ValueError('Не более 20 разделов')
    clean=[];all_ids=[]
    for section in sections:
        if not isinstance(section,dict) or set(section)!={'title','publication_ids'} or not isinstance(section['publication_ids'],list):
            raise ValueError('Некорректный раздел')
        ids=[str(parse_id(raw)) for raw in section['publication_ids']]
        all_ids+=ids
        clean.append({'title':plain(section['title'],200,required=True),'publication_ids':ids})
    if len({row['title'].casefold() for row in clean})!=len(clean):
        raise ValueError('Названия разделов должны различаться')
    if len(all_ids)>100 or len(set(all_ids))!=len(all_ids):
        raise ValueError('Не более 100 уникальных материалов в подборке')
    if all_ids and set(db.scalars(select(PUB.c.id).where(PUB.c.id.in_([parse_id(raw) for raw in all_ids]))))!={parse_id(raw) for raw in all_ids}:
        raise ValueError('Материал не найден')
    values['sections']=clean
    db.execute(select(func.pg_advisory_xact_lock(761005,3)))
    if identifier is None:
        if db.scalar(select(func.count()).select_from(COLLECTIONS))>=COLLECTION_LIMIT:
            raise RegistryConflict('Достигнут предел подборок')
        if db.scalar(select(COLLECTIONS.c.id).where(COLLECTIONS.c.slug==slug)):
            raise RegistryConflict('Адрес уже используется')
        row=db.execute(insert(COLLECTIONS).values(id=uuid4(),version=1,**values).returning(*COLLECTIONS.c)).mappings().one()
    else:
        uid=parse_id(identifier);version=payload['expected_version']
        if type(version) is not int or not 1<=version<2147483647:
            raise ValueError('Некорректная версия')
        old=db.execute(select(COLLECTIONS.c.slug,COLLECTIONS.c.version).where(COLLECTIONS.c.id==uid).with_for_update()).one_or_none()
        if old is None or old.version!=version or old.slug!=slug:
            raise RegistryConflict('Подборка изменилась; публичный адрес сохраняется')
        row=db.execute(update(COLLECTIONS).where(COLLECTIONS.c.id==uid).values(version=version+1,**values).returning(*COLLECTIONS.c)).mappings().one()
    return {**dict(row),'id':str(row['id'])}


def collection_summary(row):
    return {key:row[key] for key in ('slug','title','description','kind','sort_order')}


def public_collections(db):
    rows=db.execute(select(COLLECTIONS).where(COLLECTIONS.c.is_visible.is_(True)).order_by(COLLECTIONS.c.sort_order,COLLECTIONS.c.slug).limit(COLLECTION_LIMIT+1)).mappings().all()
    if len(rows)>COLLECTION_LIMIT:
        raise RegistryConflict('Подборки недоступны')
    return [collection_summary(row) for row in rows]


def public_collection(db,slug):
    if not isinstance(slug,str) or len(slug)>100 or not SLUG.fullmatch(slug):
        return None
    row=db.execute(select(COLLECTIONS).where(COLLECTIONS.c.slug==slug,COLLECTIONS.c.is_visible.is_(True))).mappings().one_or_none()
    if row is None:
        return None
    sections=row['sections'];ids=[uid for section in sections for uid in section['publication_ids']]
    visible={r['id']:r for r in public_targets(db,ids)}
    return {**collection_summary(row),'sections':[{'title':section['title'],'items':[visible[uid] for uid in section['publication_ids'] if uid in visible]}
            for section in sections if any(uid in visible for uid in section['publication_ids'])]}


def publication_collections(db,publication_id):
    uid=str(publication_id)
    rows=db.execute(select(COLLECTIONS).where(COLLECTIONS.c.is_visible.is_(True),COLLECTIONS.c.sections.contains([{'publication_ids':[uid]}]))
        .order_by(COLLECTIONS.c.sort_order,COLLECTIONS.c.slug).limit(COLLECTION_LIMIT+1)).mappings().all()
    if len(rows)>COLLECTION_LIMIT:
        raise RegistryConflict('Подборки недоступны')
    # One bounded public-target query for all memberships; no private titles/IDs exposed.
    ids=list(dict.fromkeys(i for row in rows for section in row['sections'] for i in section['publication_ids']))
    visible={r['id']:r for r in public_targets(db,ids)}
    result=[]
    for row in rows:
        live=[visible[i] for section in row['sections'] for i in section['publication_ids'] if i in visible]
        index=next((i for i,item in enumerate(live) if item['id']==uid),None)
        if index is not None:
            result.append({**collection_summary(row),'previous':live[index-1] if index else None,'next':live[index+1] if index+1<len(live) else None})
    return result
