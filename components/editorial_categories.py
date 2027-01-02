"""Versioned rubric management. All operations use the existing editorial DB."""
from uuid import UUID
from sqlalchemy import column, table, select, update, delete, insert, func, Uuid
from components.editorial_drafts import CATEGORY, _PUBLICATIONS, _REVISIONS, _PUBLISHED_REVISIONS, _PUBLICATION_SLUG, CATEGORY_LIMIT

ALIASES = table('category_slug_aliases', column('slug'), column('category_id', Uuid))

class CategoryConflict(Exception):
    pass

def _lock(db):
    db.execute(select(func.pg_advisory_xact_lock(761005, 2)))

def _uid(value):
    if not isinstance(value, str) or str(UUID(value)) != value:
        raise ValueError('Некорректная рубрика')
    return UUID(value)

def _payload(row):
    return {**dict(row), 'id': str(row['id']), 'parent_id': str(row['parent_id']) if row['parent_id'] else None}

def public_category_rows(db):
    """The catalog and derived navigation share visibility, ordering and size bounds."""
    rows = db.execute(select(CATEGORY).where(CATEGORY.c.is_visible.is_(True))
                      .order_by(CATEGORY.c.sort_order, CATEGORY.c.slug)
                      .limit(CATEGORY_LIMIT+1)).mappings().all()
    if len(rows) > CATEGORY_LIMIT:
        return None
    # Public visibility is inherited. A visible child beneath a hidden,
    # missing or cyclic ancestor cannot become an independent public root.
    children = {}
    for row in rows:
        children.setdefault(row['parent_id'], []).append(row['id'])
    reachable = set()
    pending = list(children.get(None, ()))
    while pending:
        uid = pending.pop()
        if uid not in reachable:
            reachable.add(uid)
            pending.extend(children.get(uid, ()))
    return [row for row in rows if row['id'] in reachable]


def list_categories(db):
    rows = db.execute(select(CATEGORY).order_by(CATEGORY.c.sort_order, CATEGORY.c.slug).limit(CATEGORY_LIMIT+1)).mappings().all()
    if len(rows) > CATEGORY_LIMIT:
        raise CategoryConflict('Достигнут предел числа рубрик')
    from components.editorial_media import CATEGORY_COVER, _MEDIA
    cover = CATEGORY_COVER.c
    covers = {row.category_id: row for row in db.execute(select(cover.category_id,cover.source_asset_id,cover.alt_text,_MEDIA.c.original_name)
        .select_from(CATEGORY_COVER.join(_MEDIA,cover.source_asset_id==_MEDIA.c.id)).where(_MEDIA.c.scope=="article_editor")).all()}
    return [{**_payload(row), **({"cover_asset_id":str(covers[row["id"]].source_asset_id),
            "cover_alt":covers[row["id"]].alt_text,"cover_name":covers[row["id"]].original_name} if row["id"] in covers else {})} for row in rows]

def change_category(db, raw_id, payload, *, remove=False):
    uid = _uid(raw_id)
    _lock(db)
    rows = db.execute(select(CATEGORY).limit(CATEGORY_LIMIT+1)).mappings().all()
    if len(rows) > CATEGORY_LIMIT:
        raise CategoryConflict('Достигнут предел числа рубрик')
    by_id = {row['id']: row for row in rows}
    current = db.execute(select(CATEGORY).where(CATEGORY.c.id == uid).with_for_update()).mappings().one_or_none()
    if current is None:
        raise ValueError('Рубрика не найдена')
    fields = {'slug','title','parent_id','description','seo_title','seo_description','is_visible','sort_order'}
    if not isinstance(payload, dict) or set(payload) != ({'expected_version'} if remove else fields | {'expected_version'}):
        raise ValueError('Проверьте поля рубрики')
    if type(payload['expected_version']) is not int or payload['expected_version'] != current['category_version']:
        raise CategoryConflict('Рубрика изменена. Обновите список.')
    if remove:
        pub = _PUBLICATIONS.c
        for query in (
            select(CATEGORY.c.id).where(CATEGORY.c.parent_id == uid),
            select(pub.id).where((pub.category_id == uid) | (pub.draft_category_id == uid)),
            select(_PUBLISHED_REVISIONS.c.publication_id).where(_PUBLISHED_REVISIONS.c.category_id == uid),
            select(pub.id).where(pub.editorial_metadata.contains({'additional_category_ids':[str(uid)]})),
            select(_REVISIONS.c.publication_id).where(_REVISIONS.c.editorial_metadata.contains({'additional_category_ids':[str(uid)]})),
            select(_PUBLISHED_REVISIONS.c.publication_id).where(_PUBLISHED_REVISIONS.c.editorial_metadata.contains({'additional_category_ids':[str(uid)]})),
            select(ALIASES.c.category_id).where(ALIASES.c.category_id == uid),
        ):
            if db.execute(query.limit(1)).first():
                raise CategoryConflict('Рубрика используется. Сначала перенесите материалы и дочерние рубрики; исторические адреса необходимо сохранить.')
        db.execute(delete(CATEGORY).where(CATEGORY.c.id == uid))
        return None
    values = {key: payload[key] for key in fields}
    slug = values['slug']
    if not isinstance(slug, str) or len(slug)>255 or not _PUBLICATION_SLUG.fullmatch(slug):
        raise ValueError('Некорректный адрес рубрики')
    for key, limit in [('title',50),('description',4000),('seo_title',255),('seo_description',1000)]:
        value = values[key]
        if not isinstance(value,str) or len(value)>limit or '\0' in value or (key=='title' and not value.strip()):
            raise ValueError('Некорректный текст рубрики')
        values[key] = value.strip()
    if type(values['is_visible']) is not bool or type(values['sort_order']) is not int or not -10000 <= values['sort_order'] <= 10000:
        raise ValueError('Некорректный порядок или видимость')
    parent = _uid(values['parent_id']) if values['parent_id'] is not None else None
    values['parent_id'] = parent
    seen = {uid}
    while parent is not None:
        if parent in seen or parent not in by_id:
            raise ValueError('Некорректная иерархия рубрик')
        seen.add(parent)
        if values['is_visible'] and not by_id[parent]['is_visible']:
            raise CategoryConflict('Родительская рубрика скрыта')
        parent = by_id[parent]['parent_id']
    if not values['is_visible'] and any(row['parent_id']==uid and row['is_visible'] for row in rows):
        raise CategoryConflict('Сначала скройте дочерние рубрики')
    if slug != current['slug']:
        if any(row['slug']==slug for row in rows) or db.execute(select(ALIASES.c.slug).where(ALIASES.c.slug==slug)).first():
            raise CategoryConflict('Этот адрес уже использован')
        db.execute(insert(ALIASES).values(slug=current['slug'], category_id=uid))
    values['category_version'] = current['category_version'] + 1
    db.execute(update(CATEGORY).where(CATEGORY.c.id==uid).values(**values))
    return _payload(db.execute(select(CATEGORY).where(CATEGORY.c.id==uid)).mappings().one())
