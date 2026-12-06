from functools import lru_cache
from hashlib import sha256
from uuid import NAMESPACE_URL, uuid5

from fastapi import Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import column, create_engine, select, table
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
CATEGORY = table("categories", *(column(key) for key in
                                ("id", "slug", "parent_id", "title", "description")))


@lru_cache(maxsize=1)
def _public_content_engine():
    return create_engine(config.database_link(), pool_pre_ping=True, pool_size=4,
                         max_overflow=0, pool_timeout=3,
                         connect_args={"connect_timeout": 3,
                                       "options": "-c statement_timeout=3000"})


def get_public_categories(request: Request) -> Response:
    """Only public category metadata from the standalone editorial database."""
    headers = {"X-JSInt-Public-API": PUBLIC_CONTRACT, "X-Content-Type-Options": "nosniff",
               "Cache-Control": "no-cache", "X-Robots-Tag": "noindex, nofollow"}
    try:
        with _public_content_engine().connect() as db:
            rows = db.execute(select(CATEGORY).order_by(CATEGORY.c.slug)
                              .limit(CATEGORY_LIMIT + 1)).mappings().all()
    except SQLAlchemyError:
        rows = None

    if rows is None or len(rows) > CATEGORY_LIMIT:
        headers["Cache-Control"] = "no-store"
        response = JSONResponse({"detail": "Categories unavailable"}, status_code=503, headers=headers)
    else:
        items = [{"id": str(row["id"]), "site_id": LOGOS_SITE_ID,
                  "parent_id": str(row["parent_id"]) if row["parent_id"] else None,
                  "slug": row["slug"], "title": row["title"], "description": row["description"]}
                 for row in rows]
        response = JSONResponse({"site": {"key": "logos", "name": "Логос"}, "items": items},
                                headers=headers)
        etag = '"' + sha256(response.body).hexdigest() + '"'
        response.headers["ETag"] = etag
        validators = {value.strip().removeprefix("W/") for value in
                      request.headers.get("if-none-match", "").split(",")}
        if "*" in validators or etag in validators:
            return Response(status_code=304, headers={**headers, "ETag": etag})

    if request.method == "HEAD":
        return Response(status_code=response.status_code, headers=dict(response.headers))
    return response
