"""Version-bound editorial links. Only live targets are projected publicly."""
import re
from sqlalchemy import table, column, select, func, Uuid
from components.editorial_metadata import plain, parse_id

# Domain and paths correspond to the separate project's public entity routes.
GENEALOGY_ORIGIN = 'https://genealogiya-i-cerkov.ru'
ENTITY_PATH = re.compile(r'/(people|churches|places)/[a-z0-9]+(?:-[a-z0-9]+)*')
PUB = table('publications',column('id',Uuid),column('slug'),column('title'),column('category_id',Uuid),
            column('is_published'),column('published_at'))
CAT = table('categories',column('id',Uuid),column('slug'),column('is_visible'))

def public_targets(db, values):
    ids=[parse_id(value) for value in values]
    if not ids:
        return []
    p,c=PUB.c,CAT.c
    q=select(p.id,p.slug,p.title,c.slug.label('category_slug')).select_from(
        PUB.outerjoin(CAT,(p.category_id==c.id)&c.is_visible.is_(True))).where(
        p.id.in_(ids),p.is_published.is_(True),p.published_at<=func.now())
    by_id={row.id:{'id':str(row.id),'title':row.title,'slug':row.slug,'category_slug':row.category_slug or 'materials'} for row in db.execute(q)}
    return [by_id[uid] for uid in ids if uid in by_id]

def _ids(values, limit):
    if not isinstance(values,list) or len(values)>limit:
        raise ValueError('Слишком много связанных материалов')
    ids=[str(parse_id(value)) for value in values]
    if len(set(ids))!=len(ids):
        raise ValueError('Повторяющийся материал')
    return ids

def snapshot_relationships(db, payload, current, publication_id):
    if not isinstance(payload,dict) or set(payload)!={'related_ids','cycle_title','cycle_ids','terms','genealogy'}:
        raise ValueError('Некорректные связи')
    related=_ids(payload['related_ids'],24)
    cycle=_ids(payload['cycle_ids'],50)
    if str(publication_id) in related:
        raise ValueError('Нельзя связать статью с самой собой')
    cycle_title=plain(payload['cycle_title'],200)
    if bool(cycle_title)!=bool(cycle):
        raise ValueError('Укажите название и состав цикла')
    # Preserve previously approved links even after withdrawal of a target,
    # but never introduce a new link to a private/unavailable publication.
    previous=set((current or {}).get('related_ids',[])+(current or {}).get('cycle_ids',[]))
    requested=set(related+cycle)-previous-{str(publication_id)}
    if {r['id'] for r in public_targets(db,sorted(requested))}!=requested:
        raise ValueError('Выберите существующие опубликованные материалы')
    terms=payload['terms']
    if not isinstance(terms,list) or len(terms)>24:
        raise ValueError('Слишком много терминов')
    clean_terms=[]
    for row in terms:
        if not isinstance(row,dict) or set(row)!={'term','definition'}:
            raise ValueError('Некорректный термин')
        term=plain(row['term'],100,required=True)
        clean_terms.append({'term':term,'term_key':term.casefold(),'definition':plain(row['definition'],2000,required=True)})
    if len({r['term'].casefold() for r in clean_terms})!=len(clean_terms):
        raise ValueError('Термин повторяется')
    external=payload['genealogy']
    if not isinstance(external,list) or len(external)>24:
        raise ValueError('Некорректные внешние ссылки')
    genealogy=[]
    for row in external:
        if not isinstance(row,dict) or set(row)!={'label','url','confirmed'} or row['confirmed'] is not True:
            raise ValueError('Подтвердите проверку публичной страницы генеалогии')
        url=plain(row['url'],512,required=True)
        if not url.startswith(GENEALOGY_ORIGIN) or not ENTITY_PATH.fullmatch(url[len(GENEALOGY_ORIGIN):]):
            raise ValueError('Допустимы только публичные адреса персон, храмов и мест проекта')
        genealogy.append({'label':plain(row['label'],200,required=True),'url':url,'confirmed':True})
    if len({r['url'] for r in genealogy})!=len(genealogy):
        raise ValueError('Ссылка повторяется')
    labels=dict((current or {}).get('labels',{}))
    labels.update({row['id']:row['title'] for row in public_targets(db,list(dict.fromkeys(related+cycle)))})
    return {'related_ids':related,'cycle_title':cycle_title,'cycle_ids':cycle,'terms':clean_terms,'genealogy':genealogy,
            'labels':{key:labels[key] for key in set(related+cycle) if key in labels}}

def public_relationships(db, value):
    if not value:
        return None
    return {'related_materials':public_targets(db,value['related_ids']),
            'cycle':{'title':value['cycle_title'],'items':public_targets(db,value['cycle_ids'])} if value['cycle_title'] else None,
            'terms':[{'term':r['term'],'definition':r['definition']} for r in value['terms']],'genealogy':[{'label':r['label'],'url':r['url']} for r in value['genealogy']]}
