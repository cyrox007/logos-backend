from functools import lru_cache
from hashlib import sha256
from uuid import NAMESPACE_URL, UUID, uuid5

from fastapi import Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import column, create_engine, func, select, table
from sqlalchemy.exc import SQLAlchemyError

from settings import config

from components.auth.decorators import get_session
from components.editorial_drafts import CATEGORY, render_reading_html
from components.editorial_media import PUBLIC_IMAGE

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
CATEGORY_LIMIT = 1000
SITE = {"key": "logos", "name": "Логос"}
PUBLICATION = table("publications", *(column(key) for key in
    ("id", "slug", "title", "source_type", "category_id", "published_at",
     "created_at", "updated_at", "is_published", "content")))
PUBLICATION_CARD_COLUMNS = tuple(col for col in PUBLICATION.c if col.key != "content")

@lru_cache(maxsize=1)
def _public_content_engine():
    return create_engine(config.database_link(), pool_pre_ping=True, pool_size=4,
                         max_overflow=0, pool_timeout=3,
                         connect_args={"connect_timeout": 3,
                                       "options": "-c statement_timeout=3000"})


def _category_payload(row):
    return {"id": str(row["id"]), "site_id": LOGOS_SITE_ID,
            "parent_id": str(row["parent_id"]) if row["parent_id"] else None,
            "slug": row["slug"], "title": row["title"], "description": row["description"]}


def _load_categories(db):
    rows = db.execute(select(CATEGORY).order_by(CATEGORY.c.slug)
                      .limit(CATEGORY_LIMIT + 1)).mappings().all()
    if len(rows) > CATEGORY_LIMIT:
        return None
    return [_category_payload(row) for row in rows]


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


def _published_filter():
    return PUBLICATION.c.is_published.is_(True), PUBLICATION.c.published_at <= func.now()


def _publication_card(row, category):
    return {"id": str(row["id"]), "slug": row["slug"], "title": row["title"],
            "source_type": row["source_type"], "excerpt": None, "category": category,
            **{field: row[field].isoformat() for field in
               ("published_at", "created_at", "updated_at")}}


def _publication_cards(db, categories, conditions, limit, offset=0):
    cats = {item["id"]: item for item in categories}
    rows = db.execute(select(*PUBLICATION_CARD_COLUMNS).where(*conditions)
                      .order_by(PUBLICATION.c.published_at.desc(), PUBLICATION.c.id.asc())
                      .limit(limit).offset(offset)).mappings()
    return [_publication_card(row, cats.get(str(row["category_id"]))) for row in rows]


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
    except SQLAlchemyError:
        return _public_json(request, {"detail": "Catalog unavailable"}, 503)
    return _public_json(request, {
        "contract": PUBLIC_CONTRACT,
        "site": {**SITE, "id": LOGOS_SITE_ID, "base_url": config.FROTEND_URL},
        "categories": categories, "latest_publications": cards,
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
    except ValueError:
        return _public_json(request, {"detail": "Invalid catalog parameters"}, 400)

    conditions = list(_published_filter())
    if category:
        conditions.append(PUBLICATION.c.category_id.in_(
            select(CATEGORY.c.id).where(CATEGORY.c.slug == category)))
    if kind:
        conditions.append(PUBLICATION.c.source_type == kind)
    try:
        with _public_db() as db:
            categories = _load_categories(db)
            if categories is None:
                return _public_json(request, {"detail": "Catalog unavailable"}, 503)
            total = db.scalar(select(func.count()).select_from(PUBLICATION).where(*conditions))
            items = _publication_cards(db, categories, conditions, limit, offset)
    except SQLAlchemyError:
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
            category = None
            if row["category_id"] is not None:
                category = db.execute(select(CATEGORY).where(CATEGORY.c.id == row["category_id"])
                                      ).mappings().one_or_none()
            item = _publication_card(row, _category_payload(category) if category else None)
            public_images = {}
            if "data-logos-editor-image" in (row["content"] or ""):
                images = PUBLIC_IMAGE.c
                copies = db.execute(select(images.source_asset_id, images.id)
                                    .where(images.publication_id == row["id"])).all()
                public_images = {source: f"/api/public/v1/sites/logos/publications/{row['id']}/images/{image_id}"
                                 for source, image_id in copies}
    except SQLAlchemyError:
        return _public_json(request, {"detail": "Publication unavailable"}, 503)
    item["content"] = render_reading_html(row["content"], public_images=public_images)
    return _public_json(request, {"site": SITE, "item": item})


def get_public_publication_image(request: Request, publication_id: UUID, image_id: UUID) -> Response:
    images = PUBLIC_IMAGE.c
    try:
        with _public_db() as db:
            row = db.execute(select(images.mime_type, images.size_bytes,
                                    images.image_bytes if request.method == "GET" else images.id)
                             .select_from(PUBLIC_IMAGE.join(PUBLICATION,
                                          images.publication_id == PUBLICATION.c.id))
                             .where(*_published_filter(), PUBLICATION.c.id == publication_id,
                                    images.id == image_id)).one_or_none()
    except SQLAlchemyError:
        return _public_json(request, {"detail": "Image unavailable"}, 503)
    if row is None:
        return _public_json(request, {"detail": "Image not found"}, 404)
    return Response(bytes(row.image_bytes) if request.method == "GET" else b"",
                    media_type=row.mime_type,
                    headers={"Cache-Control": "no-store", "Content-Length": str(row.size_bytes),
                             "Content-Disposition": "inline", "X-Content-Type-Options": "nosniff",
                             "Cross-Origin-Resource-Policy": "same-origin",
                             "X-Robots-Tag": "noindex, nofollow"})
