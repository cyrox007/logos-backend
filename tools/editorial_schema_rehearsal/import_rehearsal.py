"""Synthetic-only import rehearsal; not a production importer."""

from hashlib import sha256
import json
from uuid import uuid4

import sqlalchemy as sa


# Synthetic source has common content with different placement properties.
categories = [('root', 'rubrics', 'Разделы', None), ('lecture', 'lecture', 'Лекции', 'root')]
publications = {
    'shared': ('jsint', 'Общая лекция'),
    'draft': ('logos', 'Черновик'),
    'jsint-only': ('jsint', 'Чужая публикация'),
}
placements = [
    ('shared', 'jsint', 'jsint-alias', 'other', False),
    ('shared', 'logos', 'logos-alias', 'lecture', True),
    ('draft', 'logos', 'logos-draft', 'lecture', False),
    ('jsint-only', 'jsint', 'jsint-only', 'other', True),
]
pages = [('about', 'about', 'О проекте', True)]
blocks = [('intro', 'about', 'text', {'text': 'О проекте'})]
media = [
    ('shared-image', ['logos', 'jsint'], True, b'synthetic-image'),
    ('private-file', ['logos'], False, b'synthetic-private'),
    ('jsint-file', ['jsint'], True, b'synthetic-foreign'),
]
scope = 'synthetic-jsint-snapshot'

def sql(conn, statement, **params):
    return conn.execute(sa.text(statement), params)

def identity(conn, kind, source_key):
    # Ledger unique on source and target; the destination UUID is not a source ID.
    params = dict(scope=scope, kind=kind, key=source_key)
    result = sql(conn, """
      INSERT INTO rehearsal.source_map(namespace, object_kind, source_id, target_id)
      VALUES (:scope, :kind, :key, :new_id) ON CONFLICT (namespace, object_kind, source_id) DO NOTHING
      RETURNING target_id
      """, **params, new_id=uuid4()).scalar()
    return result if result is not None else sql(conn, """
      SELECT target_id FROM rehearsal.source_map
      WHERE namespace=:scope AND object_kind=:kind AND source_id=:key
      """, **params).scalar_one()

def replay(conn, extra_category=None, *, source_placements=placements):
    selected = [row for row in source_placements if row[1] == 'logos']
    allowed_categories = {row[0] for row in categories}
    if any(row[3] not in allowed_categories for row in selected):
        raise ValueError('placement references foreign category')
    cat_ids, page_ids = {}, {}
    for src, slug, title, parent in categories + ([extra_category] if extra_category else []):
        obj = cat_ids[src] = identity(conn, 'category', src)
        sql(conn, """INSERT INTO categories(id,slug,title,parent_id) VALUES (:id,:slug,:title,:parent)
            ON CONFLICT(id) DO UPDATE SET slug=EXCLUDED.slug,title=EXCLUDED.title,parent_id=EXCLUDED.parent_id""",
            id=obj, slug=slug, title=title, parent=cat_ids[parent] if parent else None)
    for src, _, slug, category, visible in selected:
        sql(conn, """INSERT INTO publications(id,slug,title,content,source_type,extra_data,category_id,is_published)
            VALUES (:id,:slug,:title,'Вымышленный текст','lecture',CAST(:profile AS jsonb),:category,:visible)
            ON CONFLICT(id) DO UPDATE SET slug=EXCLUDED.slug,category_id=EXCLUDED.category_id,
                is_published=EXCLUDED.is_published""",
            id=identity(conn, 'publication', src), slug=slug, title=publications[src][1],
            profile=json.dumps({'schema':'logos.lecture','version':1}), category=cat_ids[category], visible=visible)
    for src, slug, title, visible in pages:
        obj = page_ids[src] = identity(conn, 'page', src)
        sql(conn, """INSERT INTO pages(id,slug,title,is_published) VALUES (:id,:slug,:title,:visible)
            ON CONFLICT(id) DO UPDATE SET slug=EXCLUDED.slug,is_published=EXCLUDED.is_published""",
            id=obj, slug=slug, title=title, visible=visible)
    for src, parent, kind, settings in blocks:
        sql(conn, """INSERT INTO page_blocks(id,page_id,block_type,settings)
            VALUES (:id,:page,:kind,CAST(:settings AS jsonb))
            ON CONFLICT(id) DO UPDATE SET settings=EXCLUDED.settings""",
            id=identity(conn, 'block', src), page=page_ids[parent], kind=kind, settings=json.dumps(settings))
    for src, assigned, visible, data in media:
        if 'logos' not in assigned:
            continue
        sql(conn, """INSERT INTO media_assets(id,storage_key,original_name,extension,mime_type,size_bytes,sha256,is_public)
            VALUES (:id,:key,:name,'bin','application/octet-stream',:size,:digest,:visible)
            ON CONFLICT(id) DO UPDATE SET sha256=EXCLUDED.sha256,is_public=EXCLUDED.is_public""",
            id=identity(conn, 'media', src), key='fixture/'+src, name=src+'.bin', size=len(data),
            digest=sha256(data).hexdigest(), visible=visible)

def snapshot(conn):
    return {table: sql(conn, f'SELECT * FROM {table} ORDER BY 1,2,3').all()
            for table in ('categories','publications','pages','page_blocks','media_assets','rehearsal.source_map')}

def exercise_import(engine: sa.Engine) -> None:
    """Only run after the schema rehearsal has recreated empty editorial tables."""
    with engine.begin() as conn:
        assert sql(conn, "SELECT version_num FROM alembic_version").scalar_one() == "logos_0001_editorial"
        sql(conn, 'CREATE SCHEMA rehearsal')
        sql(conn, """CREATE TABLE rehearsal.source_map(
            namespace text, object_kind text, source_id text, target_id uuid NOT NULL,
            PRIMARY KEY(namespace, object_kind, source_id), UNIQUE(target_id)
        )""")
        assert all(not rows for rows in snapshot(conn).values())
        replay(conn)
        before = snapshot(conn)
        assert [len(v) for v in before.values()] == [2, 2, 1, 1, 2, 8]
        assert sql(conn, 'SELECT slug FROM publications ORDER BY slug').scalars().all() == [
            'logos-alias', 'logos-draft'
        ]
        assert sql(conn, 'SELECT slug FROM publications WHERE is_published').scalars().all() == ['logos-alias']
        assert sql(conn, 'SELECT storage_key FROM media_assets ORDER BY storage_key').scalars().all() == [
            'fixture/private-file', 'fixture/shared-image'
        ]
        assert sql(conn, 'SELECT storage_key FROM media_assets WHERE is_public').scalars().all() == [
            'fixture/shared-image'
        ]
        assert sql(conn, """SELECT c.slug FROM publications p JOIN categories c ON c.id = p.category_id
            WHERE p.slug='logos-alias'""").scalar_one() == 'lecture'
        assert sql(conn, """SELECT p.slug FROM pages p JOIN page_blocks b ON p.id=b.page_id""").scalar_one() == 'about'

    with engine.begin() as conn:
        replay(conn)
        assert snapshot(conn) == before

    # The entire failing transaction, including earlier inserts, must roll back.
    colliding = [row if row[0] != 'draft' else ('draft', 'logos', 'logos-alias', 'lecture', False)
                 for row in placements]
    try:
        with engine.begin() as conn:
            replay(conn, extra_category=('rollback', 'rollback', 'Откат', 'root'),
                   source_placements=colliding)
    except sa.exc.IntegrityError as error:
        assert error.orig.pgcode == '23505'
    else:
        raise AssertionError('slug collision was not rejected')

    with engine.connect() as conn:
        assert snapshot(conn) == before
        assert placements[0] == ('shared', 'jsint', 'jsint-alias', 'other', False)

    print('PASS: 8 stable mappings across 5 tables; foreign records excluded, drafts and media private, conflict rolled back')
