"""Shared ordered collections/courses referencing canonical publications only."""
import re
import json
from hashlib import sha256
from uuid import uuid4
from sqlalchemy import Boolean, Integer, Uuid, column, func, insert, select, table, update, case
from sqlalchemy.dialects.postgresql import JSONB
from components.editorial_metadata import plain, parse_id, RegistryConflict
from components.editorial_relationships import public_targets, PUB

COLLECTIONS=table('editorial_collections',column('id',Uuid),column('slug'),column('title'),column('description'),
    column('kind'),column('sort_order',Integer),column('is_visible',Boolean),column('sections',JSONB),column('version',Integer))
COLLECTION_LIMIT=100
SLUG=re.compile(r'[a-z0-9]+(?:-[a-z0-9]+)*')


def write_collection(db,payload,identifier=None):
    fields={'slug','title','description','kind','sort_order','is_visible','sections'}
    expected_fields=fields|({'expected_version'} if identifier else set())
    structured=isinstance(payload,dict) and 'section_schema' in payload
    if not isinstance(payload,dict) or set(payload)!=expected_fields|({'section_schema'} if structured else set()) or (structured and (type(payload['section_schema']) is not int or payload['section_schema']!=2)):
        raise ValueError('Некорректная подборка')
    values={key:payload[key] for key in fields}
    slug=plain(values['slug'],100,required=True)
    if not SLUG.fullmatch(slug) or values['kind'] not in ('project','course') or type(values['sort_order']) is not int or not -10000<=values['sort_order']<=10000 or type(values['is_visible']) is not bool:
        raise ValueError('Некорректные параметры подборки')
    values.update(slug=slug,title=plain(values['title'],200,required=True),description=plain(values['description'],4000))
    sections=values['sections']
    if not isinstance(sections,list) or len(sections)>20:
        raise ValueError('Не более 20 разделов')
    clean=[];all_ids=[];stack=[];seen=set()
    for section in sections:
        required={'title','publication_ids'}|({'id','parent_id','spoiler_warning'} if structured else set())
        if not isinstance(section,dict) or set(section)!=required or not isinstance(section['publication_ids'],list):
            raise ValueError('Некорректный раздел')
        ids=[str(parse_id(raw)) for raw in section['publication_ids']]
        all_ids+=ids
        row={'title':plain(section['title'],200,required=True),'publication_ids':ids}
        if structured:
            sid=str(parse_id(section['id']));parent=section['parent_id']
            if sid in seen or type(section['spoiler_warning']) is not bool:raise ValueError('Повтор или некорректный раздел')
            if parent is None:stack=[]
            else:
                parent=str(parse_id(parent))
                if parent not in stack:raise ValueError('Родитель должен предшествовать своим подразделам')
                stack=stack[:stack.index(parent)+1]
            if len(stack)>=3:raise ValueError('Не более трёх уровней разделов')
            stack.append(sid);seen.add(sid)
            row.update(id=sid,parent_id=parent,spoiler_warning=section['spoiler_warning'])
        clean.append(row)
    if len({(row.get('parent_id'),row['title'].casefold()) for row in clean})!=len(clean):
        raise ValueError('Названия соседних разделов должны различаться')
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
        old=db.execute(select(COLLECTIONS.c.slug,COLLECTIONS.c.version,COLLECTIONS.c.sections).where(COLLECTIONS.c.id==uid).with_for_update()).one_or_none()
        if old is None or old.version!=version or old.slug!=slug:
            raise RegistryConflict('Подборка изменилась; публичный адрес сохраняется')
        if any('id' in row for row in old.sections) and not structured:
            raise RegistryConflict('Иерархию нельзя заменить старым плоским форматом')
        row=db.execute(update(COLLECTIONS).where(COLLECTIONS.c.id==uid).values(version=version+1,**values).returning(*COLLECTIONS.c)).mappings().one()
    return {**dict(row),'id':str(row['id'])}


def collection_summary(row):
    return {key:row[key] for key in ('slug','title','description','kind','sort_order')}


def public_collections(db):
    rows=db.execute(select(COLLECTIONS).where(COLLECTIONS.c.is_visible.is_(True)).order_by(COLLECTIONS.c.sort_order,COLLECTIONS.c.slug).limit(COLLECTION_LIMIT+1)).mappings().all()
    if len(rows)>COLLECTION_LIMIT:
        raise RegistryConflict('Подборки недоступны')
    return [collection_summary(row) for row in rows]


def _project_sections(sections,visible):
    if not sections or not all('id' in row for row in sections):
        return [{'title':section['title'],'items':[visible[uid] for uid in section['publication_ids'] if uid in visible]}
                for section in sections if any(uid in visible for uid in section['publication_ids'])]
    byid={s['id']:s for s in sections};live=set()
    for section in sections:
        if any(uid in visible for uid in section['publication_ids']):
            sid=section['id']
            while sid is not None and sid not in live:
                live.add(sid);sid=byid[sid]['parent_id']
    result=[];projected={}
    for section in sections:
        if section['id'] not in live:continue
        parent=projected.get(section['parent_id'])
        row={'id':section['id'],'parent_id':section['parent_id'],
             'depth':parent['depth']+1 if parent else 0,
             'spoiler_warning':section['spoiler_warning'] or bool(parent and parent['spoiler_warning']),
             'title':section['title'],'items':[visible[uid] for uid in section['publication_ids'] if uid in visible]}
        projected[row['id']]=row;result.append(row)
    return result


# Legacy versionless public content uses a content fingerprint only for change
# detection; this is not an authentication or cryptographic security primitive.
PDF_VOLUME_SIZE=8
_PUBLIC_VERSIONS=table('publications',column('id',Uuid),column('published_version',Integer),column('content'))
def course_manifest(db,item):
    chapters=[(section,target) for section in item['sections'] for target in section['items']]
    ids=[parse_id(target['id']) for _,target in chapters]
    p=_PUBLIC_VERSIONS.c
    versions={str(row.id):(row.published_version,row.legacy_hash) for row in db.execute(
        select(p.id,p.published_version,case((p.published_version.is_(None),func.md5(func.coalesce(p.content,''))),else_=None).label('legacy_hash')).where(p.id.in_(ids)))}
    if any(str(uid) not in versions for uid in ids):raise RegistryConflict('Состав подборки изменился')
    shape=[item['slug'],item['title'],item['description'],
           [[section.get('id'),section.get('parent_id'),section['title'],section.get('spoiler_warning',False),
             [[target['id'],target['slug'],target['title'],target['category_slug'],versions[target['id']]] for target in section['items']]] for section in item['sections']]]
    revision=sha256(json.dumps(shape,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()
    return revision,[(section,target,versions[target['id']]) for section,target in chapters]


def public_collection(db,slug):
    if not isinstance(slug,str) or len(slug)>100 or not SLUG.fullmatch(slug):
        return None
    row=db.execute(select(COLLECTIONS).where(COLLECTIONS.c.slug==slug,COLLECTIONS.c.is_visible.is_(True))).mappings().one_or_none()
    if row is None:return None
    sections=row['sections'];ids=[uid for section in sections for uid in section['publication_ids']]
    visible={r['id']:r for r in public_targets(db,ids)}
    item={**collection_summary(row),'sections':_project_sections(sections,visible)}
    count=sum(len(section['items']) for section in item['sections'])
    if item['kind']=='course' and count and (count>24 or any('id' in section for section in sections)):
        revision,chapters=course_manifest(db,item)
        item['pdf_revision']=revision
        item['pdf_volumes']=[{'number':i//PDF_VOLUME_SIZE+1,'chapter_count':min(PDF_VOLUME_SIZE,len(chapters)-i)} for i in range(0,len(chapters),PDF_VOLUME_SIZE)]
    return item


def publication_collections(db,publication_id):
    uid=str(publication_id)
    rows=db.execute(select(COLLECTIONS).where(COLLECTIONS.c.is_visible.is_(True),COLLECTIONS.c.sections.contains([{'publication_ids':[uid]}]))
        .order_by(COLLECTIONS.c.sort_order,COLLECTIONS.c.slug).limit(COLLECTION_LIMIT+1)).mappings().all()
    if len(rows)>COLLECTION_LIMIT:
        raise RegistryConflict('Подборки недоступны')
    ids=list(dict.fromkeys(i for row in rows for section in row['sections'] for i in section['publication_ids']))
    visible={r['id']:r for r in public_targets(db,ids)}
    result=[]
    for row in rows:
        projected=_project_sections(row['sections'],visible)
        live=[{**target,**({'spoiler_warning':True} if section.get('spoiler_warning') else {})} for section in projected for target in section['items']]
        index=next((i for i,item in enumerate(live) if item['id']==uid),None)
        if index is not None:
            result.append({**collection_summary(row),'previous':live[index-1] if index else None,'next':live[index+1] if index+1<len(live) else None})
    return result
