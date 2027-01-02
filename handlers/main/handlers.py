from functools import lru_cache
from hashlib import sha256
from uuid import NAMESPACE_URL, UUID, uuid5

from fastapi import Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import Text, cast, column, create_engine, func, or_, select, table
from sqlalchemy.exc import SQLAlchemyError

from settings import config

from components.auth.decorators import get_session
from components.editorial_drafts import CATEGORY, render_reading_html, _draft_image_ids
from components.editorial_media import PUBLIC_IMAGE, CATEGORY_COVER
from components.editorial_categories import ALIASES, public_category_rows
from components.public_search import search_conditions, search_vector, search_query, search_text, RUSSIAN

@get_session
async def get_main_content(request: Request, db_session = None):
    return {
        "status": "ok",
        "data": {
            "last_articles": [],
            "articles": [],
        }
    }


PUBLIC_CONTRACT = "jsint-public-v1"
LOGOS_SITE_ID = str(uuid5(NAMESPACE_URL, "urn:logos:public-site"))
SITE = {"key": "logos", "name": "Логос"}
from sqlalchemy.dialects.postgresql import JSONB
from components.editorial_metadata import parse_id, RegistryConflict
from components.editorial_collections import public_collections, public_collection, publication_collections
from components.editorial_relationships import public_relationships
from components.editorial_reading_context import public_context,BOOKS

PUBLICATION = table("publications", *(column(key) for key in
    ("id", "slug", "title", "source_type", "category_id", "published_at",
     "created_at", "updated_at", "is_published", "content", "edition_published_at", "published_cover_asset_id", "published_version")),
    column("editorial_metadata", JSONB))
PUBLICATION_CARD_COLUMNS = tuple(col for col in PUBLICATION.c if col.key != "content")

@lru_cache(maxsize=1)
def _public_content_engine():
    return create_engine(config.database_link(), pool_pre_ping=True, pool_size=4,
                         max_overflow=0, pool_timeout=3,
                         connect_args={"connect_timeout": 3,
                                       "options": "-c statement_timeout=3000"})


def _category_payload(row, cover=None):
    return {"id": str(row["id"]), "site_id": LOGOS_SITE_ID,
            "parent_id": str(row["parent_id"]) if row["parent_id"] else None,
            "slug": row["slug"], "title": row["title"], "description": row["description"],
            **({"cover_image": cover} if cover is not None else {})}


def _load_categories(db):
    rows = public_category_rows(db)
    if rows is None:
        return None
    covers = _category_covers(db, [row["id"] for row in rows])
    return [_category_payload(row, covers.get(row["id"])) for row in rows]


def _public_json(request: Request, payload: dict, status: int = 200) -> Response:
    headers = {"X-JSInt-Public-API": PUBLIC_CONTRACT, "X-Content-Type-Options": "nosniff",
               "Cache-Control": "no-cache" if status == 200 else "no-store",
               "X-Robots-Tag": "noindex, nofollow"}
    response = JSONResponse(payload, status_code=status, headers=headers)
    if status == 200:
        etag = '"' + sha256(response.body).hexdigest() + '"'
        response.headers["ETag"] = etag
        validators = {value.strip().removeprefix("W/") for value in
                      request.headers.get("if-none-match", "").split(",")}
        if "*" in validators or etag in validators:
            return Response(status_code=304, headers={**headers, "ETag": etag})
    if request.method == "HEAD":
        return Response(status_code=status, headers=dict(response.headers))
    return response


def _public_db():
    return _public_content_engine().connect().execution_options(
        isolation_level="REPEATABLE READ", postgresql_readonly=True)


def get_public_logo(request: Request, image_id: UUID) -> Response:
    from components.site_settings import LOGO
    try:
        with _public_db() as db:
            row=db.execute(select(LOGO.c.mime_type,LOGO.c.image_bytes).where(LOGO.c.id==image_id,LOGO.c.site_id==1)).one_or_none()
    except SQLAlchemyError:
        return Response(status_code=503,headers={"Cache-Control":"no-store"})
    if row is None:
        return Response(status_code=404,headers={"Cache-Control":"no-store"})
    return Response(bytes(row.image_bytes) if request.method=="GET" else b"",media_type=row.mime_type,headers={"Cache-Control":"no-cache","X-Content-Type-Options":"nosniff","Content-Length":str(len(row.image_bytes))})


def get_public_settings(request: Request) -> Response:
    from components.site_settings import read_settings, SettingsConflict
    try:
        with _public_db() as db:
            return _public_json(request, {"settings": read_settings(db, public=True)})
    except (SQLAlchemyError, SettingsConflict, RegistryConflict):
        return _public_json(request, {"detail":"Settings unavailable"}, 503)


def get_public_info_page(request: Request, slug: str) -> Response:
    from components.site_settings import read_info_page
    try:
        with _public_db() as db:
            item = read_info_page(db, slug)
    except SQLAlchemyError:
        return _public_json(request, {"detail":"Page unavailable"}, 503)
    return _public_json(request, {"site": SITE, "item":item, "page":item}) if item else _public_json(request, {"detail":"Page not found"}, 404)


def get_public_categories(request: Request) -> Response:
    """Only public category metadata from the standalone editorial database."""
    try:
        with _public_db() as db:
            items = _load_categories(db)
    except SQLAlchemyError:
        items = None
    if items is None:
        return _public_json(request, {"detail": "Categories unavailable"}, 503)
    return _public_json(request, {"site": SITE, "items": items})


def _category_match(db, categories, slug):
    """Resolve canonical slugs or aliases only within the visible taxonomy."""
    found = next((row for row in categories if row["slug"] == slug), None)
    if found is not None:
        return found
    alias = db.scalar(select(ALIASES.c.category_id).where(ALIASES.c.slug == slug))
    return next((row for row in categories if str(row["id"]) == str(alias)), None) if alias else None


def get_public_category(request: Request, slug: str) -> Response:
    if not slug or len(slug) > 255:
        return _public_json(request, {"detail": "Category not found"}, 404)
    try:
        with _public_db() as db:
            rows = public_category_rows(db)
            if rows is None:
                return _public_json(request, {"detail": "Category unavailable"}, 503)
            row = _category_match(db, rows, slug)
            if row is None:
                return _public_json(request, {"detail": "Category not found"}, 404)
            children = [child for child in rows if child["parent_id"] == row["id"]]
            covers = _category_covers(db, [row["id"], *(child["id"] for child in children)])
    except SQLAlchemyError:
        return _public_json(request, {"detail": "Category unavailable"}, 503)
    return _public_json(request, {"site": SITE, "item": {
        **_category_payload(row, covers.get(row["id"])),
        "seo_title": row["seo_title"], "seo_description": row["seo_description"],
    }, "children": [_category_payload(child, covers.get(child["id"])) for child in children]})


def _published_filter():
    return PUBLICATION.c.is_published.is_(True), PUBLICATION.c.published_at <= func.now()


def _publication_card(row, category, cover=None, categories=None):
    metadata = row["editorial_metadata"]
    card = {"id": str(row["id"]), "slug": row["slug"], "title": row["title"],
            "source_type": row["source_type"], "excerpt": metadata.get("abstract") if metadata else None, "category": category,
            **({"cover_image": cover} if cover is not None else {}),
            **{field: row[field].isoformat() for field in
               ("published_at", "created_at", "updated_at")}}
    if row["published_version"] is not None:
        card["published_version"] = row["published_version"]
    card["edition_published_at"] = row["edition_published_at"].isoformat() if row["edition_published_at"] else None
    if categories is not None:
        # Primary route stays unchanged. Secondary visible rubrics never create duplicate rows.
        ids=(metadata or {}).get('additional_category_ids',[])
        card['categories']=([category] if category else [])+[categories[uid] for uid in ids if uid in categories and (not category or uid!=category['id'])]
    if metadata is not None:
        card["data"] = {"schema":"logos.article", "version":1, "data":{
            "authors":[{"id":a["id"],"name":a["name"]} for a in metadata["authors"]],
            "abstract":metadata["abstract"], "keywords":metadata["keywords"], **({"classification":metadata["classification"]} if "classification" in metadata else {})}}
    return card


def _publication_cards(db, categories, conditions, limit, offset=0, query=""):
    cats = {item["id"]: item for item in categories}
    order = [PUBLICATION.c.published_at.desc(), PUBLICATION.c.id.asc()]
    columns = list(PUBLICATION_CARD_COLUMNS)
    if query:
        tsquery = search_query(query)
        rank = func.ts_rank_cd(search_vector(PUBLICATION), tsquery)
        order.insert(0, rank.desc())
        columns.append(func.ts_headline(RUSSIAN, search_text(PUBLICATION),
            tsquery, "MaxWords=25, MinWords=8, MaxFragments=1, StartSel=⟦, StopSel=⟧").label("search_excerpt"))
    rows = db.execute(select(*columns).where(*conditions)
                      .order_by(*order).limit(limit).offset(offset)).mappings().all()
    items = []
    covers = _article_covers(db, rows)
    for row in rows:
        item = _publication_card(row, cats.get(str(row["category_id"])), covers.get(row["id"]), cats)
        if query:
            # The frontend renders these as text nodes, not HTML.
            import re
            excerpt = (row["search_excerpt"] or "")[:500]
            parts = re.split(r"(⟦[^⟦⟧]*⟧)", excerpt)
            item["excerpt"] = excerpt.replace("⟦", "").replace("⟧", "")
            item["excerpt_parts"] = [{"text": part.strip("⟦⟧"), "highlight": part.startswith("⟦") and part.endswith("⟧")} for part in parts if part]
        items.append(item)
    return items


def _publication_parameter(params, name, default, limit):
    values = params.getlist(name)
    if len(values) > 1 or (values and len(values[0]) > limit):
        raise ValueError
    return values[0].strip() if values else default


def get_public_bootstrap(request: Request) -> Response:
    limits = request.query_params.getlist("limit")
    try:
        if len(limits) > 1 or (limits and len(limits[0]) > 12):
            raise ValueError
        limit = min(24, max(1, int(limits[0]))) if limits else 12
    except ValueError:
        return _public_json(request, {"detail": "Invalid limit"}, 400)

    try:
        with _public_db() as db:
            categories = _load_categories(db)
            if categories is None:
                return _public_json(request, {"detail": "Catalog unavailable"}, 503)
            cards = _publication_cards(db, categories, _published_filter(), limit)
            collections=public_collections(db)
    except (SQLAlchemyError, RegistryConflict):
        return _public_json(request, {"detail": "Catalog unavailable"}, 503)
    return _public_json(request, {
        "contract": PUBLIC_CONTRACT,
        "site": {**SITE, "id": LOGOS_SITE_ID, "base_url": config.FROTEND_URL},
        "categories": categories, "latest_publications": cards, "collections":collections,
    })


def get_public_publications(request: Request) -> Response:
    params = request.query_params
    try:
        limit = min(100, max(1, int(_publication_parameter(params, "limit", "20", 12))))
        offset = max(0, int(_publication_parameter(params, "offset", "0", 12)))
        if offset > 10_000:
            raise ValueError
        category = _publication_parameter(params, "category", "", 255)
        kind = _publication_parameter(params, "type", "", 50)
        query = _publication_parameter(params, "q", "", 160)
        author = _publication_parameter(params, "author", "", 36)
        author = str(parse_id(author)) if author else None
        origin = _publication_parameter(params, "origin", "", 20)
        if origin not in ("", "author", "archive"):
            raise ValueError
        date_from = _publication_parameter(params, "from", "", 10)
        date_to = _publication_parameter(params, "to", "", 10)
        search = search_conditions(PUBLICATION, query, date_from, date_to)
    except ValueError:
        return _public_json(request, {"detail": "Invalid catalog parameters"}, 400)

    conditions = [*_published_filter(), *search]
    if origin:
        conditions.append(PUBLICATION.c.editorial_metadata.contains({"classification":{"origin":origin}}))
    if author:
        conditions.append(PUBLICATION.c.editorial_metadata.contains({"authors":[{"id":author}]}))
    if kind:
        conditions.append(PUBLICATION.c.source_type == kind)
    try:
        with _public_db() as db:
            categories = _load_categories(db)
            if categories is None:
                return _public_json(request, {"detail": "Catalog unavailable"}, 503)
            if category:
                selected = _category_match(db, categories, category)
                ids = [UUID(selected["id"])] if selected else []
                conditions.append(select(CATEGORY.c.id).where(CATEGORY.c.id.in_(ids),
                    or_(PUBLICATION.c.category_id == CATEGORY.c.id,
                        func.jsonb_exists(PUBLICATION.c.editorial_metadata.op('->')('additional_category_ids'), cast(CATEGORY.c.id, Text)))).exists())
            total = db.scalar(select(func.count()).select_from(PUBLICATION).where(*conditions))
            items = _publication_cards(db, categories, conditions, limit, offset, query=query)
    except (SQLAlchemyError, RegistryConflict):
        return _public_json(request, {"detail": "Catalog unavailable"}, 503)
    return _public_json(request, {
        "site": SITE, "items": items, "pagination": {"limit": limit, "offset": offset, "total": total},
    })


def get_public_publication(request: Request, slug: str) -> Response:
    if not slug or len(slug) > 255:
        return _public_json(request, {"detail": "Publication not found"}, 404)
    try:
        with _public_db() as db:
            row = db.execute(select(PUBLICATION)
                             .where(*_published_filter(), PUBLICATION.c.slug == slug)
                             ).mappings().one_or_none()
            if row is None:
                return _public_json(request, {"detail": "Publication not found"}, 404)
            visible_categories = _load_categories(db)
            if visible_categories is None:
                return _public_json(request, {"detail":"Catalog unavailable"}, 503)
            by_id = {cat["id"]: cat for cat in visible_categories}
            category = by_id.get(str(row["category_id"]))
            # Preserve the detail contract: its primary rubric has no cover.
            primary = {key: value for key, value in category.items() if key != "cover_image"} if category else None
            item = _publication_card(row, primary, _article_covers(db,[row]).get(row["id"]), by_id)
            item["collections"]=publication_collections(db,row["id"])
            metadata = row["editorial_metadata"]
            if metadata and "relationships" in metadata:
                item["relationships"] = public_relationships(db, metadata["relationships"])
            public_images = {}
            if "data-logos-editor-image" in (row["content"] or ""):
                images = PUBLIC_IMAGE.c
                copies = db.execute(select(images.source_asset_id, images.id)
                                    .where(images.publication_id == row["id"])).all()
                public_images = {source: f"/api/public/v1/sites/logos/publications/{row['id']}/images/{image_id}"
                                 for source, image_id in copies}
    except (SQLAlchemyError, RegistryConflict):
        return _public_json(request, {"detail": "Publication unavailable"}, 503)
    if row["editorial_metadata"] is not None:
        item["data"]["data"] = {key:value for key,value in row["editorial_metadata"].items() if key in {"authors","abstract","keywords","bibliography","classification"}}
    if row['editorial_metadata'] and 'reading_context' in row['editorial_metadata']:
        item['reading_context']=public_context(row['editorial_metadata']['reading_context'])
    item["content"] = render_reading_html(row["content"], public_images=public_images)
    return _public_json(request, {"site": SITE, "item": item})


def get_public_author(request: Request, author_id: str) -> Response:
    try:
        uid = str(parse_id(author_id))
        params = request.query_params
        limit = min(100, max(1, int(_publication_parameter(params, "limit", "24", 12))))
        offset = max(0, int(_publication_parameter(params, "offset", "0", 12)))
        if offset > 10_000:
            raise ValueError
    except ValueError:
        return _public_json(request, {"detail": "Invalid author parameters"}, 400)
    conditions = (*_published_filter(), PUBLICATION.c.editorial_metadata.contains({"authors":[{"id":uid}]}))
    try:
        with _public_db() as db:
            meta = db.scalar(select(PUBLICATION.c.editorial_metadata).where(*conditions)
                .order_by(PUBLICATION.c.edition_published_at.desc().nullslast(), PUBLICATION.c.id.asc()).limit(1))
            if meta is None:
                return _public_json(request, {"detail":"Author not found"}, 404)
            author = next(a for a in meta["authors"] if a["id"] == uid)
            categories = _load_categories(db)
            if categories is None:
                return _public_json(request, {"detail":"Catalog unavailable"}, 503)
            total = db.scalar(select(func.count()).select_from(PUBLICATION).where(*conditions))
            items = _publication_cards(db, categories, conditions, limit, offset)
    except SQLAlchemyError:
        return _public_json(request, {"detail":"Author unavailable"}, 503)
    return _public_json(request, {"site":SITE, "author":author, "items":items, "pagination":{"limit":limit,"offset":offset,"total":total}})


def get_public_dictionary(request: Request) -> Response:
    from sqlalchemy import literal_column, Text
    try:
        limit = min(100,max(1,int(_publication_parameter(request.query_params,"limit","24",12))))
        offset = max(0,int(_publication_parameter(request.query_params,"offset","0",12)))
        query = _publication_parameter(request.query_params,"q","",100)
        if offset > 10_000:
            raise ValueError
        with _public_db() as db:
            terms = func.jsonb_array_elements(PUBLICATION.c.editorial_metadata.op("->")("relationships").op("->")("terms")).table_valued("value").lateral()
            base = PUBLICATION.join(terms,literal_column("true"))
            term = terms.c.value.cast(JSONB)
            conditions = [*_published_filter()]
            if query:
                conditions.append(term.op("->>")("term_key").cast(Text).contains(query.casefold(), autoescape=True))
            total = db.scalar(select(func.count()).select_from(base).where(*conditions))
            rows = db.execute(select(PUBLICATION.c.id,PUBLICATION.c.slug,PUBLICATION.c.title,
                PUBLICATION.c.category_id,term.label("term")).select_from(base).where(*conditions)
                .order_by(term.op("->>")("term"),PUBLICATION.c.id).limit(limit).offset(offset)).mappings().all()
            cats = {item["id"]:item for item in (_load_categories(db) or [])}
            items = [{"term":row["term"]["term"],"definition":row["term"]["definition"],
                      "article":{"slug":row["slug"],"title":row["title"],"category_slug":cats.get(str(row["category_id"]),{}).get("slug","materials")}} for row in rows]
    except ValueError:
        return _public_json(request, {"detail":"Invalid dictionary parameters"},400)
    except SQLAlchemyError:
        return _public_json(request, {"detail":"Dictionary unavailable"},503)
    return _public_json(request, {"items":items,"pagination":{"limit":limit,"offset":offset,"total":total}})


def get_public_publication_image(request: Request, publication_id: UUID, image_id: UUID) -> Response:
    images = PUBLIC_IMAGE.c
    try:
        with _public_db() as db:
            row = db.execute(select(images.mime_type, images.size_bytes,
                                    images.image_bytes if request.method == "GET" else images.id,
                                    images.source_asset_id, PUBLICATION.c.content, PUBLICATION.c.published_cover_asset_id)
                             .select_from(PUBLIC_IMAGE.join(PUBLICATION,
                                          images.publication_id == PUBLICATION.c.id))
                             .where(*_published_filter(), PUBLICATION.c.id == publication_id,
                                    images.id == image_id)).one_or_none()
    except SQLAlchemyError:
        return _public_json(request, {"detail": "Image unavailable"}, 503)
    if row is None or (row.source_asset_id != row.published_cover_asset_id and row.source_asset_id not in _draft_image_ids(row.content)):
        return _public_json(request, {"detail": "Image not found"}, 404)
    return Response(bytes(row.image_bytes) if request.method == "GET" else b"",
                    media_type=row.mime_type,
                    headers={"Cache-Control": "no-store", "Content-Length": str(row.size_bytes),
                             "Content-Disposition": "inline", "X-Content-Type-Options": "nosniff",
                             "Cross-Origin-Resource-Policy": "same-origin"})


def _category_covers(db, ids):
    c = CATEGORY_COVER.c
    if not ids:
        return {}
    rows = db.execute(select(c.category_id,c.id,c.alt_text).where(c.category_id.in_(ids))).all()
    return {row.category_id: {"url":f"/api/public/v1/sites/logos/categories/{row.category_id}/cover/{row.id}",
                              "alt":row.alt_text} for row in rows}


def _article_covers(db, rows):
    choices = {row["id"]:row["published_cover_asset_id"] for row in rows if row["published_cover_asset_id"]}
    if not choices:
        return {}
    c = PUBLIC_IMAGE.c
    found = db.execute(select(c.publication_id,c.source_asset_id,c.id,c.alt_text)
              .where(c.publication_id.in_(choices),c.source_asset_id.in_(set(choices.values())))).all()
    return {row.publication_id: {"url":f"/api/public/v1/sites/logos/publications/{row.publication_id}/images/{row.id}",
                                 "alt":row.alt_text}
            for row in found if choices[row.publication_id]==row.source_asset_id}


def get_public_category_cover(request: Request, category_id: UUID, image_id: UUID) -> Response:
    c = CATEGORY_COVER.c
    try:
        with _public_db() as db:
            rows = public_category_rows(db)
            if rows is None:
                return _public_json(request, {"detail": "Image unavailable"}, 503)
            if not any(row["id"] == category_id for row in rows):
                return _public_json(request, {"detail": "Image not found"}, 404)
            row = db.execute(select(c.mime_type,c.size_bytes,c.image_bytes if request.method=="GET" else c.id)
                .select_from(CATEGORY_COVER.join(CATEGORY,c.category_id==CATEGORY.c.id))
                .where(CATEGORY.c.is_visible.is_(True),c.category_id==category_id,c.id==image_id)).one_or_none()
    except SQLAlchemyError:
        return _public_json(request, {"detail":"Image unavailable"},503)
    if row is None:
        return _public_json(request, {"detail":"Image not found"},404)
    return Response(bytes(row.image_bytes) if request.method=="GET" else b"",media_type=row.mime_type,
        headers={"Cache-Control":"no-store","Content-Length":str(row.size_bytes),"Content-Disposition":"inline",
                 "X-Content-Type-Options":"nosniff","Cross-Origin-Resource-Policy":"same-origin"})


def get_public_collections(request: Request) -> Response:
    try:
        with _public_db() as db:
            items=public_collections(db)
    except (SQLAlchemyError, RegistryConflict):
        return _public_json(request,{"detail":"Collections unavailable"},503)
    return _public_json(request,{"site":SITE,"items":items})


def get_public_collection(request: Request,slug:str) -> Response:
    try:
        with _public_db() as db:
            item=public_collection(db,slug)
    except SQLAlchemyError:
        return _public_json(request,{"detail":"Collection unavailable"},503)
    return _public_json(request,{"site":SITE,"item":item}) if item else _public_json(request,{"detail":"Collection not found"},404)


def get_public_scripture_books(request:Request) -> Response:
    return _public_json(request,{"items":[{"name":name,"chapters":count} for name,count in BOOKS.items()]})


def _public_reference(request,identifier,kind):
    try:
        uid=str(parse_id(identifier))
        params=request.query_params
        limit=min(100,max(1,int(_publication_parameter(params,'limit','24',12))))
        offset=max(0,int(_publication_parameter(params,'offset','0',12)))
        if offset>10_000:raise ValueError
    except ValueError:
        return _public_json(request,{"detail":"Invalid reference"},400)
    predicate={"reading_context":{"works":[{"id":uid}]}} if kind=='work' else {"bibliography":[{"id":uid}]}
    conditions=(*_published_filter(),PUBLICATION.c.editorial_metadata.contains(predicate))
    try:
        with _public_db() as db:
            meta=db.scalar(select(PUBLICATION.c.editorial_metadata).where(*conditions).order_by(PUBLICATION.c.edition_published_at.desc().nullslast(),PUBLICATION.c.id).limit(1))
            if meta is None:return _public_json(request,{"detail":"Reference not found"},404)
            rows=meta['reading_context']['works'] if kind=='work' else meta['bibliography']
            reference=next(row for row in rows if row['id']==uid)
            categories=_load_categories(db)
            if categories is None:return _public_json(request,{"detail":"Catalog unavailable"},503)
            total=db.scalar(select(func.count()).select_from(PUBLICATION).where(*conditions))
            items=_publication_cards(db,categories,conditions,limit,offset)
    except SQLAlchemyError:
        return _public_json(request,{"detail":"Reference unavailable"},503)
    return _public_json(request,{"site":SITE,"item":reference,"items":items,"pagination":{"limit":limit,"offset":offset,"total":total}})


def get_public_work(request:Request,identifier:str) -> Response:
    return _public_reference(request,identifier,'work')


def get_public_source(request:Request,identifier:str) -> Response:
    return _public_reference(request,identifier,'source')


def get_public_attachment(request:Request,slug:str,asset_id:UUID) -> Response:
    from components.editorial_media import _MEDIA,MAX_IMAGE_BYTES,_ALLOWED
    from urllib.parse import quote
    headers={"Cache-Control":"no-store","X-Content-Type-Options":"nosniff","X-Robots-Tag":"noindex, nofollow","Content-Security-Policy":"default-src 'none'; sandbox"}
    if not slug or len(slug)>255:return Response(status_code=404,headers=headers)
    try:
        with _public_db() as db:
            metadata=db.scalar(select(PUBLICATION.c.editorial_metadata).where(*_published_filter(),PUBLICATION.c.slug==slug))
            item=next((row for row in ((metadata or {}).get('reading_context') or {}).get('attachments',[]) if row['asset_id']==str(asset_id)),None)
            if not item:return Response(status_code=404,headers=headers)
            m=_MEDIA.c
            row=db.execute(select(m.private_image,m.mime_type,m.size_bytes,m.sha256).where(m.id==asset_id,m.scope=="article_editor",m.is_public.is_(False),m.private_image.is_not(None),m.size_bytes.between(1,MAX_IMAGE_BYTES),m.mime_type.in_(tuple(_ALLOWED)))).one_or_none()
            if row is None or row.mime_type!=item['mime_type'] or row.size_bytes!=item['size_bytes'] or row.sha256!=item['sha256']:
                return Response(status_code=404,headers=headers)
            data=bytes(row.private_image)
            if len(data)!=item['size_bytes'] or sha256(data).hexdigest()!=item['sha256']:return Response(status_code=404,headers=headers)
    except SQLAlchemyError:return Response(status_code=503,headers=headers)
    return Response(data if request.method=='GET' else b'',media_type=item['mime_type'],headers={**headers,'Content-Length':str(item['size_bytes']),'Content-Disposition':"attachment; filename*=UTF-8''"+quote(item['name'],safe='')})


def get_public_sources(request:Request) -> Response:
    from sqlalchemy import literal_column, distinct
    try:
        limit=min(100,max(1,int(_publication_parameter(request.query_params,'limit','24',12))))
        offset=max(0,int(_publication_parameter(request.query_params,'offset','0',12)))
        if offset>10_000:raise ValueError
    except ValueError:return _public_json(request,{"detail":"Invalid parameters"},400)
    try:
        with _public_db() as db:
            sources=func.jsonb_array_elements(PUBLICATION.c.editorial_metadata.op('->')('bibliography')).table_valued('value').lateral()
            base=PUBLICATION.join(sources,literal_column('true'));source=sources.c.value.cast(JSONB);uid=source.op('->>')('id').cast(Text)
            conditions=_published_filter()
            total=db.scalar(select(func.count(distinct(uid))).select_from(base).where(*conditions))
            latest=select(uid.label('uid'),source.label('source')).select_from(base).where(*conditions).distinct(uid).order_by(uid,PUBLICATION.c.edition_published_at.desc().nullslast(),PUBLICATION.c.id).subquery()
            rows=db.execute(select(latest.c.source).order_by(latest.c.source.op('->>')('description').cast(Text),latest.c.uid).limit(limit).offset(offset)).scalars().all()
    except SQLAlchemyError:return _public_json(request,{"detail":"Sources unavailable"},503)
    return _public_json(request,{"site":SITE,"items":rows,"pagination":{"limit":limit,"offset":offset,"total":total}})
