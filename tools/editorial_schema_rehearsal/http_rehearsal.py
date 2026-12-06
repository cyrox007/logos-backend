"""Loopback-only HTTP verification using the synthetic imported PostgreSQL rows."""

from functools import partial
from http.client import HTTPConnection
import json
import sys
from pathlib import Path
from threading import Thread
from wsgiref.simple_server import WSGIRequestHandler, make_server

import sqlalchemy as sa

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import logos_contract_fixture as fixture


def category(row):
    return {"id": str(row.id), "site_id": fixture.SITE["id"], "slug": row.slug,
            "parent_id": str(row.parent_id) if row.parent_id else None,
            "title": row.title, "description": row.description}

def publication(row, cats, detail=False):
    result = {"id": str(row.id), "title": row.title, "slug": row.slug, "source_type": row.source_type,
        "excerpt": row.content, "category": cats.get(row.category_id),
        "published_at": row.published_at.isoformat() if row.published_at else None,
        "created_at": row.created_at.isoformat(), "updated_at": row.updated_at.isoformat(), "data": row.extra_data}
    if detail:
        result["content"] = "<p>Вымышленный текст</p>"  # HTTP fixture; do not serve arbitrary source HTML.
    return result

def payload(engine, path, env):
    with engine.connect().execution_options(postgresql_readonly=True) as db:
        cats = {r.id: category(r) for r in db.execute(sa.text("SELECT * FROM categories ORDER BY slug"))}
        records = list(db.execute(sa.text("""
            SELECT * FROM publications WHERE is_published
            ORDER BY published_at DESC NULLS LAST, id
        """)))
        if path == fixture.API + "/bootstrap":
            limit = min(24,max(1,int(fixture._query(env,"limit","12"))))
            return {"contract":fixture.CONTRACT,"site":fixture.SITE,"categories":list(cats.values()),
                    "latest_publications":[publication(r,cats) for r in records[:limit]]}
        if path == fixture.API + "/categories":
            return {"site":fixture.SITE_SHORT,"items":list(cats.values())}
        if path == fixture.API + "/publications":
            slug = fixture._query(env,"category","")
            kind = fixture._query(env,"type","")
            limit = min(100,max(1,int(fixture._query(env,"limit","20"))))
            offset = max(0,int(fixture._query(env,"offset","0")))
            items = [publication(r,cats) for r in records
                     if (not slug or (r.category_id in cats and cats[r.category_id]["slug"] == slug))
                     and (not kind or r.source_type == kind)]
            return {"site":fixture.SITE_SHORT,"items":items[offset:offset+limit],
                    "pagination":{"limit":limit,"offset":offset,"total":len(items)}}
        if path.startswith(fixture.API + "/publications/"):
            slug = path.removeprefix(fixture.API + "/publications/")
            row = next((r for r in records if r.slug == slug),None)
            if row is not None:
                return {"site":fixture.SITE_SHORT,"item":publication(row,cats,True)}
        if path.startswith(fixture.API + "/pages/"):
            page = db.execute(sa.text("SELECT * FROM pages WHERE slug=:slug AND is_published"),
                              {"slug":path.removeprefix(fixture.API + "/pages/")}).first()
            if page is not None:
                blocks = db.execute(sa.text("""SELECT * FROM page_blocks
                    WHERE page_id=:page AND is_enabled ORDER BY position,id"""),{"page":page.id})
                return {"site":fixture.SITE_SHORT,"page":{"slug":page.slug,"title":page.title,
                    "seo":{"title":page.seo_title,"description":page.seo_description},
                    "blocks":[{"id":str(b.id),"type":b.block_type,"position":b.position,"settings":b.settings}
                              for b in blocks],"updated_at":page.updated_at.isoformat()}}
    return None

class QuietHandler(WSGIRequestHandler):
    def log_message(self, format, *args):
        pass


def exercise_http(engine: sa.Engine, *, empty: bool = False) -> None:
    view = partial(fixture.application, payload_lookup=partial(payload, engine), serve_media=False)
    with make_server("127.0.0.1", 0, view, handler_class=QuietHandler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        thread.start()
        try:
            def get(path, code=200, *, etag=None, method="GET", api=True):
                headers = {"Origin": fixture.ORIGIN}
                if etag:
                    headers["If-None-Match"] = etag
                conn = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
                try:
                    conn.request(method, (fixture.API if api else "") + path, headers=headers)
                    response = conn.getresponse()
                    body = response.read()
                    assert response.status == code, (path, response.status, code)
                    if code != 200 or method == "HEAD":
                        assert not body, (method, path)
                        return None
                    assert response.headers["X-JSInt-Public-API"] == fixture.CONTRACT
                    assert response.headers["Access-Control-Allow-Origin"] == fixture.ORIGIN
                    assert "X-JSInt-Public-API" in response.headers["Access-Control-Expose-Headers"]
                    return json.loads(body), response.headers["ETag"]
                finally:
                    conn.close()

            bootstrap, etag = get("/bootstrap")
            if empty:
                assert bootstrap["categories"] == [] and bootstrap["latest_publications"] == []
                assert get("/categories")[0]["items"] == []
                listing = get("/publications?limit=1")[0]
                assert listing["items"] == [] and listing["pagination"] == {"limit": 1, "offset": 0, "total": 0}
                get("/bootstrap", 304, etag=etag)
                get("/bootstrap", method="HEAD")
                get("/bootstrap", 405, method="POST")
                for path in ("/publications/logos-alias", "/pages/about"):
                    get(path, 404)
                get(fixture.MEDIA, 404, api=False)
                print("PASS HTTP: empty Logos database, no fallback records or media, unchanged API contract")
                return

            assert [x["slug"] for x in bootstrap["latest_publications"]] == ["logos-alias"]
            get("/bootstrap", 304, etag=etag)
            assert {x["slug"] for x in get("/categories")[0]["items"]} == {"lecture", "rubrics"}
            listing = get("/publications?category=lecture&type=lecture&limit=1")[0]
            assert listing["pagination"] == {"limit": 1, "offset": 0, "total": 1}
            assert listing["items"][0]["slug"] == "logos-alias"
            assert get("/publications?category=lecture&offset=1")[0]["items"] == []
            item, initial_tag = get("/publications/logos-alias")
            assert item["item"]["title"] == "Общая лекция"
            assert item["item"]["data"]["schema"] == "logos.lecture"
            assert get("/pages/about")[0]["page"]["blocks"][0]["settings"]["text"] == "О проекте"
            for path in ("/publications/logos-draft", "/publications/jsint-alias",
                         "/publications/jsint-only", "/pages/not-published"):
                get(path, 404)
            get(fixture.MEDIA, 404, api=False)
            get("/bootstrap", 405, method="POST")
            get("/bootstrap", method="HEAD")

            # Prove this is a database read, rather than the original in-memory sample.
            with engine.begin() as db:
                result = db.execute(sa.text(
                    "UPDATE publications SET title = :title WHERE slug = 'logos-alias'"
                ), {"title": "Новый тестовый заголовок"})
                assert result.rowcount == 1
            revised, revised_tag = get("/publications/logos-alias", etag=initial_tag)
            assert revised["item"]["title"] == "Новый тестовый заголовок"
            assert revised_tag != initial_tag
            get("/publications/logos-alias", 304, etag=revised_tag)
        finally:
            server.shutdown()
            thread.join()
    print("PASS HTTP: five imported routes, visibility, CORS, ETag, filters, read-only and changed PostgreSQL row")
