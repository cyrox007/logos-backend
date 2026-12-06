from functools import lru_cache
from hashlib import sha256
from uuid import NAMESPACE_URL, uuid5

from fastapi import Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import column, create_engine, func, select, table
from sqlalchemy.exc import SQLAlchemyError

from settings import config

from components.auth.decorators import get_session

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
     "created_at", "updated_at", "is_published")))
CATEGORY = table("categories", *(column(key) for key in
                                ("id", "slug", "parent_id", "title", "description")))


@lru_cache(maxsize=1)
def _public_content_engine():
    return create_engine(config.database_link(), pool_pre_ping=True, pool_size=4,
                         max_overflow=0, pool_timeout=3,
                         connect_args={"connect_timeout": 3,
                                       "options": "-c statement_timeout=3000"})


def _load_categories(db):
    rows = db.execute(select(CATEGORY).order_by(CATEGORY.c.slug)
                      .limit(CATEGORY_LIMIT + 1)).mappings().all()
    if len(rows) > CATEGORY_LIMIT:
        return None
    return [{"id": str(row["id"]), "site_id": LOGOS_SITE_ID,
             "parent_id": str(row["parent_id"]) if row["parent_id"] else None,
             "slug": row["slug"], "title": row["title"], "description": row["description"]}
            for row in rows]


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
            cats = {item["id"]: item for item in categories}
            rows = db.execute(select(PUBLICATION).where(
                PUBLICATION.c.is_published.is_(True),
                PUBLICATION.c.published_at <= func.now(),
            ).order_by(PUBLICATION.c.published_at.desc(), PUBLICATION.c.id.asc())
                .limit(limit)).mappings()
            cards = [{"id": str(row["id"]), "slug": row["slug"], "title": row["title"],
                      "source_type": row["source_type"], "excerpt": None,
                      "category": cats.get(str(row["category_id"])),
                      **{field: row[field].isoformat() for field in
                         ("published_at", "created_at", "updated_at")}}
                     for row in rows]
    except SQLAlchemyError:
        return _public_json(request, {"detail": "Catalog unavailable"}, 503)
    return _public_json(request, {
        "contract": PUBLIC_CONTRACT,
        "site": {**SITE, "id": LOGOS_SITE_ID, "base_url": config.FROTEND_URL},
        "categories": categories, "latest_publications": cards,
    })
