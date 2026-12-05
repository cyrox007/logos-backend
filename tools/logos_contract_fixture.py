"""Loopback-only WSGI fixture for the existing Logos public API contract."""
from hashlib import sha256
import json
from urllib.parse import parse_qs
from wsgiref.simple_server import make_server

ORIGIN = "http://127.0.0.1:8080"
STAND_BASE = "http://127.0.0.1:8090"
API = "/api/public/v1/sites/logos"
CONTRACT = "jsint-public-v1"
MEDIA = "/media/00000000-0000-4000-8000-000000000003/sample.svg"
STAMP = "2026-01-01T00:00:00+00:00"
SITE = {
    "id": "00000000-0000-4000-8000-000000000001",
    "key": "logos", "name": "Логос (тестовый)", "base_url": ORIGIN,
}
CATEGORY = {
    "id": "00000000-0000-4000-8000-000000000002",
    "site_id": SITE["id"], "slug": "samples", "parent_id": None,
    "title": "Синтетические материалы", "description": None,
}
PUBLISHED = [
    {
        "id": "00000000-0000-4000-8000-000000000004",
        "title": "Тестовая статья", "slug": "sample-article", "source_type": "article",
        "excerpt": "Синтетический текст.", "category": CATEGORY, "published_at": STAMP,
        "created_at": STAMP, "updated_at": STAMP,
        "data": {"schema": "logos.article", "version": 1, "data": {"abstract": "Пример"}},
    },
    {
        "id": "00000000-0000-4000-8000-000000000005",
        "title": "Тестовая лекция", "slug": "sample-lecture", "source_type": "lecture",
        "excerpt": "Синтетический текст.", "category": CATEGORY, "published_at": STAMP,
        "created_at": STAMP, "updated_at": STAMP,
        "data": {"schema": "logos.lecture", "version": 1, "data": {"speaker": "Пример"}},
    },
]
SITE_SHORT = {name: SITE[name] for name in ("key", "name")}


def _query(environ, field, default):
    return parse_qs(environ.get("QUERY_STRING", ""), keep_blank_values=True).get(field, [default])[0]


def _payload(path, env):
    if path == API + "/bootstrap":
        limit = min(24, max(1, int(_query(env, "limit", "12"))))
        return {"contract": CONTRACT, "site": SITE, "categories": [CATEGORY],
                "latest_publications": PUBLISHED[:limit]}
    if path == API + "/categories":
        return {"site": SITE_SHORT, "items": [CATEGORY]}
    if path == API + "/publications":
        category = _query(env, "category", "").strip()
        if category and category != CATEGORY["slug"]:
            return {"site": {"key": "logos"}, "items": [],
                    "pagination": {"limit": 20, "offset": 0, "total": 0}}
        kind = _query(env, "type", "").strip()
        items = [item for item in PUBLISHED if not kind or item["source_type"] == kind]
        limit = min(100, max(1, int(_query(env, "limit", "20"))))
        offset = max(0, int(_query(env, "offset", "0")))
        return {"site": SITE_SHORT, "items": items[offset:offset + limit],
                "pagination": {"limit": limit, "offset": offset, "total": len(items)}}
    if path.startswith(API + "/publications/"):
        slug = path.removeprefix(API + "/publications/")
        item = next((entry for entry in PUBLISHED if entry["slug"] == slug), None)
        if item:
            content = f'<p>Синтетический текст.</p><img src="{STAND_BASE}{MEDIA}" alt="Пример">'
            return {"site": SITE_SHORT, "item": {**item, "content": content}}
    if path == API + "/pages/about":
        return {"site": SITE_SHORT, "page": {"slug": "about", "title": "О стенде",
                "seo": {"title": "О стенде", "description": None}, "blocks": [], "updated_at": STAMP}}
    return None


def application(env, start_response, *, payload_lookup=_payload, serve_media=True):
    path = env["PATH_INFO"]
    method = env.get("REQUEST_METHOD", "GET")
    status = "200 OK"
    headers = [("X-Content-Type-Options", "nosniff")]
    if method not in {"GET", "HEAD"}:
        status, body = "405 Method Not Allowed", b""
        headers.append(("Allow", "GET, HEAD"))
    elif serve_media and path == MEDIA:
        body = b'<svg xmlns="http://www.w3.org/2000/svg" width="1" height="1"/>'
        headers.append(("Content-Type", "image/svg+xml"))
    else:
        try:
            payload = payload_lookup(path, env)
        except ValueError:
            status, body = "400 Bad Request", b""
        else:
            if payload is None:
                status, body = "404 Not Found", b""
            else:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                etag = '"' + sha256(body).hexdigest() + '"'
                headers.extend([("Content-Type", "application/json"), ("ETag", etag),
                                ("X-JSInt-Public-API", CONTRACT), ("Vary", "Origin"),
                                ("X-Robots-Tag", "noindex, nofollow")])
                if env.get("HTTP_ORIGIN") == ORIGIN:
                    headers.extend([("Access-Control-Allow-Origin", ORIGIN),
                                    ("Access-Control-Allow-Methods", "GET"),
                                    ("Access-Control-Expose-Headers", "ETag, X-JSInt-Public-API")])
                if env.get("HTTP_IF_NONE_MATCH") == etag:
                    status, body = "304 Not Modified", b""
    if not status.startswith("304"):
        headers.append(("Content-Length", str(len(body))))
    start_response(status, headers)
    return [b"" if method == "HEAD" else body]


if __name__ == "__main__":
    with make_server("127.0.0.1", 8090, application) as server:
        print("Стенд синтетического API: http://127.0.0.1:8090")
        server.serve_forever()
