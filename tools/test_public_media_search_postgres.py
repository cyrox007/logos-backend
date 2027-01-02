"""Public media discovery through the real hosted HTTPS/PG entrypoint, synthetic only."""
from io import BytesIO
import json
import os
import re
import ssl
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import build_opener, HTTPSHandler, ProxyHandler, Request
from uuid import uuid4, UUID
from xml.etree import ElementTree as ET

from PIL import Image
from fastapi import Request as ASGIRequest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from components.auth.editor_sessions import issue_after_verified_login
from components.editorial_media import prepare_editor_image
from tools.test_public_pages_postgres import HeadData, NoRedirect


# Only the emitted wildcard rules are needed here. Google uses the longest
# matching path; Yandex sorts by prefix length and applies the last match.
# All tested paths have either a unique Allow longer than /api/ or only
# Disallow. Test both precedence calculations independently; no private
# content access depends on robots.txt.
def matched_rules(robots, url):
    rules = []
    for line in robots.decode("ascii").splitlines():
        name, _, value = line.partition(":")
        if name.lower() not in ("allow", "disallow"):
            continue
        path = value.strip()
        pattern = re.escape(path.removesuffix("$")).replace(r"\*", ".*")
        if path.endswith("$"):
            pattern += "$"
        if re.match(pattern, url):
            rules.append((path, name.lower() == "allow"))
    return rules


def google_allows(robots, path):
    return max(matched_rules(robots, path),
               key=lambda item: (len(item[0]), item[1]), default=("", True))[1]


def yandex_allows(robots, path):
    result = True
    for _, allowed in sorted(matched_rules(robots, path), key=lambda item: (len(item[0]), item[1])):
        result = allowed
    return result


class PublicMediaSearch(TestCase):
    def setUp(self):
        target = make_url(os.environ["LOGOS_EDITOR_TEST_DSN"])
        self.origin = os.environ["LOGOS_EDITOR_TEST_HTTPS"]
        self.assertEqual(target.host, "127.0.0.1")
        self.assertTrue(target.database.endswith("_test"))
        self.assertEqual(urlsplit(self.origin).hostname, target.host)
        self.assertEqual(urlsplit(self.origin).scheme, "https")
        self.engine = create_engine(target)
        self.addCleanup(self.engine.dispose)
        self.opener = build_opener(ProxyHandler({}), NoRedirect(),
            HTTPSHandler(context=ssl.create_default_context(cafile=os.environ["LOGOS_EDITOR_TEST_CERT"])))
        self.public = "/api/public/v1/sites/logos"
        self.editor = "/api/editor"

    def call(self, method, path, status, *, token=None, payload=None, raw=None, headers=None):
        h = {"Origin": self.origin} if token else {}
        if token:
            h["Cookie"] = "__Secure-logos-editor=" + token
        h.update(headers or {})
        if payload is not None:
            raw = json.dumps(payload).encode()
            h["Content-Type"] = "application/json"
        try:
            response = self.opener.open(Request(self.origin + path, method=method, data=raw, headers=h), timeout=10)
        except HTTPError as exc:
            response = exc
        with response:
            data = response.read()
            self.assertEqual(response.status, status, (method, path, data[:300]))
            return data, response.headers

    def assert_crawl(self, robots, path, expected):
        for name, allows in (("Google", google_allows), ("Yandex", yandex_allows)):
            with self.subTest(engine=name, path=path):
                self.assertEqual(allows(robots, path), expected)

    def test_exact_public_media_rules_keep_other_routes_blocked(self):
        rob, h = self.call("GET", "/robots.txt", 200)
        self.assertIn("text/plain", h["Content-Type"])
        self.assertIn(("Sitemap: " + self.origin + "/sitemap.xml").encode(), rob)
        self.assertIn(b"Disallow: /editor", rob)
        self.assertIn(b"Disallow: /api/", rob)
        self.assertEqual(rob.count(b"User-agent: *"), 1)
        self.assertNotIn(b"Allow: /api/\n", rob)
        self.assertEqual(self.call("HEAD", "/robots.txt", 200)[0], b"")
        uid, image = str(uuid4()), str(uuid4())
        for path in (f"{self.public}/publications/{uid}/images/{image}",
                     f"{self.public}/categories/{uid}/cover/{image}",
                     f"{self.public}/logo/{image}", "/catalog/materials/demo"):
            self.assert_crawl(rob, path, True)
        for path in (f"{self.public}/publications/{uid}/pdf",
                     f"{self.public}/publications/{uid}/attachments/{image}",
                     f"{self.public}/publications/{uid}",
                     f"{self.public}/publications/{uid}/Images/{image}",
                     f"{self.public}/publications/slug/images/{image}",
                     f"{self.public}/categories/{uid}/cover/",
                     f"{self.public}/categories/{uid}/Cover/{image}",
                     f"{self.public}/Logo/{image}", f"{self.public}/logo/file", f"{self.public}/settings",
                     f"{self.public}/media/{image}", f"{self.editor}/media/{image}/preview",
                     "/api/unknown", "/editor", "/editor/settings"):
            self.assert_crawl(rob, path, False)

    def test_unavailable_public_images_preserve_noindex(self):
        # The existing failure branch does not depend on the success header.
        # Inject only DB unavailability, not any publication/access decision.
        from handlers.main import handlers
        for handler in (handlers.get_public_publication_image, handlers.get_public_category_cover):
            for method in ("GET", "HEAD"):
                with self.subTest(handler=handler.__name__, method=method):
                    req = ASGIRequest({"type":"http","method":method,"headers":[]})
                    with patch.object(handlers, "_public_db", side_effect=SQLAlchemyError("fixture")):
                        response = handler(req, uuid4(), uuid4())
                    self.assertEqual(response.status_code, 503)
                    self.assertEqual(response.headers["X-Robots-Tag"], "noindex, nofollow")
                    self.assertEqual(response.headers["Cache-Control"], "no-store")
                    self.assertIn("application/json", response.headers["Content-Type"])

    def test_published_media_og_indexability_and_visibility(self):
        uid, marker = uuid4(), uuid4().hex
        slug, cat_slug = "seo-" + marker, "seo-cat-" + marker
        assets, categories = [], []
        with Session(self.engine) as db, db.begin():
            # The stand is isolated, not the live Logos database.
            self.assertEqual(db.scalar(text("SELECT count(*) FROM site_logo_snapshot")), 0)
            db.execute(text("""INSERT INTO users(uid,phone,email,password,firstname,surname,patronymic,
                monc,holy_orders,role,user_image,status,register_date,is_deleted)
                VALUES(:id,:phone,:email,'fixture-only','SEO тест','','',false,false,999,'fixture','offline',now(),false)"""),
                {"id":uid, "phone":str(uid), "email":f"{uid}@example.test"})
            db.execute(text("INSERT INTO editor_grants(user_uid,editor_role) VALUES(:uid,'admin')"), {"uid":uid})
            token = issue_after_verified_login(db, uid)
        def cleanup():
            with self.engine.begin() as conn:
                conn.execute(text("DELETE FROM site_logo_snapshot WHERE source_asset_id=ANY(:ids)"), {"ids":assets})
                conn.execute(text("DELETE FROM publications WHERE slug IN (:slug,:other)"), {"slug":slug, "other":slug+"-draft"})
                conn.execute(text("DELETE FROM categories WHERE id=ANY(:ids)"), {"ids":categories})
                conn.execute(text("DELETE FROM media_assets WHERE id=ANY(:ids)"), {"ids":assets})
                conn.execute(text("DELETE FROM users WHERE uid=:uid"), {"uid":uid})
        self.addCleanup(cleanup)
        def editor(method, path, status, payload=None, raw=None, headers=None):
            data, _ = self.call(method, self.editor + path, status, token=token,
                                payload=payload, raw=raw, headers=headers)
            return json.loads(data)
        def public(path, status=200):
            data, headers = self.call("GET", self.public + path, status)
            self.assertEqual(headers["X-Robots-Tag"], "noindex, nofollow")
            return json.loads(data)
        pic = BytesIO()
        Image.new("RGB", (16, 12), "blue").save(pic, "PNG")
        raw = pic.getvalue()
        asset = editor("POST", "/media", 201, raw=raw,
                        headers={"Content-Type":"image/png", "X-Logos-Filename":"seo-fixture.png"})["id"]
        assets.append(UUID(asset))
        img_bytes = prepare_editor_image(raw, "image/png", "seo-fixture.png")[3]
        cat = editor("POST", "/categories", 201, {"slug":cat_slug,"title":"Рубрика SEO"})
        categories.append(UUID(cat["id"]))
        editor("POST", "/categories/"+cat["id"]+"/cover", 200,
               {"expected_version":0,"asset_id":asset,"alt":"Обложка рубрики","confirm_public":True})
        rubric = next(item for item in public("/categories")["items"] if item["id"] == cat["id"])
        cat_cover = rubric["cover_image"]["url"]
        config = editor("GET", "/settings", 200)
        logo_config = {"expected_version":config["version"],"asset_id":asset,"confirm_public":True,"alt":"Логотип стенда"}
        updated = editor("PUT", "/settings/logo", 200, logo_config)
        logo = public("/settings")["settings"]["logo_image"]["url"]
        draft = editor("POST", "/drafts", 201, {"slug":slug,"title":"SEO тест","category_id":cat["id"]})
        article_id = draft["publication_id"]; draft_path = "/drafts/" + article_id
        saved = editor("PUT", draft_path, 200,
            {"expected_version":0,"title":"SEO тест","content":('<p>Публичный синтетический текст.</p><figure><img data-logos-editor-image="' + asset +
                '" alt="Иллюстрация &amp; текст"><figcaption>Подпись <a href="/catalog/materials/demo">Источник</a></figcaption></figure>'
                '<p><a href="/catalog/materials/demo"><img data-logos-editor-image="' + asset + '" alt="Ссылка"></a></p>'),
             "cover_asset_id":asset})
        foreign = editor("POST", "/drafts", 201, {"slug":slug+"-draft","title":"Закрытый SEO тест"})
        foreign_id = foreign["publication_id"]
        editor("PUT", "/drafts/"+foreign_id, 200,
            {"expected_version":0,"title":"Закрытый SEO тест","content":"<p>Не опубликовано.</p>","cover_asset_id":asset})
        self.call("GET", self.public+"/publications/"+slug, 404)
        self.call("GET", f"{self.public}/publications/{article_id}/images/{asset}", 404)
        editor("POST", draft_path+"/publish", 200, {"expected_version":saved["version"],"include_images":True})
        item = public("/publications/"+slug)["item"]
        cover = item["cover_image"]["url"]
        self.assertNotIn(asset, cover)
        image_id = cover.rsplit("/", 1)[-1]
        article = f"/catalog/{cat_slug}/{slug}"
        page, h = self.call("GET", article, 200)
        from handlers.main.public_pages import _reading_image_links
        reading = item["content"]
        self.assertNotIn("article-image-zoom", reading)  # API remains the sanitized source.
        illustration = re.search(r'<img src="([^"]+)" alt="Иллюстрация &amp; текст"', reading).group(1)
        self.assertIn(('<a class="article-image-zoom" href="' + illustration +
                       '" aria-label="Открыть изображение: Иллюстрация &amp; текст"><img').encode(), page)
        self.assertIn(('<a href="/catalog/materials/demo"><img src="' + illustration +
                       '" alt="Ссылка" loading="lazy"></a>').encode(), page)
        self.assertIn(b'<figcaption>', page)
        self.assertIn(_reading_image_links(reading).encode(), page)
        self.assertEqual(self.call("GET", illustration, 200)[0], img_bytes)
        head = HeadData(page.decode())
        self.assertEqual(head.canonical, [self.origin+article])
        self.assertEqual(head.meta["og:image"], self.origin+cover)
        ld = json.loads("".join(head.data))
        self.assertEqual(ld["image"], self.origin+cover)
        self.assertEqual(ld["url"], self.origin+article)
        self.assertEqual(ld["@type"], "Article")
        self.assertIsNone(h.get("X-Robots-Tag"))
        home, _ = self.call("GET", "/", 200)
        self.assertIn(logo.encode(), home)
        rob, _ = self.call("GET", "/robots.txt", 200)
        for path in (cover, cat_cover, logo):
            self.assert_crawl(rob, path, True)
            for method in ("GET", "HEAD"):
                with self.subTest(path=path, method=method):
                    body, headers = self.call(method, path, 200)
                    self.assertEqual(headers["Content-Type"], "image/png")
                    self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
                    self.assertEqual(int(headers["Content-Length"]), len(img_bytes))
                    self.assertEqual(body, img_bytes if method == "GET" else b"")
                    self.assertIsNone(headers.get("X-Robots-Tag"))
                    if path != logo:
                        self.assertEqual(headers["Cache-Control"], "no-store")
                        self.assertEqual(headers["Cross-Origin-Resource-Policy"], "same-origin")
                        self.assertEqual(headers["Content-Disposition"], "inline")
                    else:
                        self.assertEqual(headers["Cache-Control"], "no-cache")
        # '*' may also match a query suffix. This is the same existing
        # media endpoint, not another API route; it returns identical bytes.
        query_body, query_headers = self.call("GET", cover+"?download=1", 200)
        self.assertEqual(query_body, img_bytes)
        self.assertEqual(query_headers["Content-Type"], "image/png")
        for path in (f"{self.public}/publications/{foreign_id}/images/{image_id}",
                     f"{self.public}/publications/{article_id}/images/{asset}",
                     f"{self.public}/publications/{article_id}/images/{uuid4()}"):
            for method in ("GET", "HEAD"):
                _, h = self.call(method, path, 404)
                self.assertEqual(h["X-Robots-Tag"], "noindex, nofollow")
        private = f"{self.editor}/media/{asset}/preview"
        self.assert_crawl(rob, private, False)
        denied, h = self.call("GET", private, 401, headers={"Origin":self.origin})
        self.assertIn("application/json", h["Content-Type"])
        self.assertEqual(h["Cache-Control"], "no-store")
        self.assertNotEqual(denied, img_bytes)
        _, h = self.call("GET", private, 200, token=token)
        self.assertEqual(h["X-Robots-Tag"], "noindex, nofollow")
        xml, _ = self.call("GET", "/sitemap.xml", 200)
        locations = [x.text for x in ET.fromstring(xml).findall(".//{http://www.sitemaps.org/schemas/sitemap/0.9}loc")]
        self.assertIn(self.origin+article, locations)
        self.assertFalse(any("/api/" in loc or foreign_id in loc or slug+"-draft" in loc for loc in locations))
        _, h = self.call("GET", "/materials?q=fixture", 200)
        self.assertEqual(h["X-Robots-Tag"], "noindex, nofollow")
        _, h = self.call("GET", "/editor", 200)
        self.assertEqual(h["X-Robots-Tag"], "noindex, nofollow")
        editor("POST", draft_path+"/lifecycle", 200,
               {"operation":"withdraw","expected_version":saved["version"],"expected_state_version":1})
        self.call("GET", article, 404)
        for method in ("GET", "HEAD"):
            _, h = self.call(method, cover, 404)
            self.assertEqual(h["X-Robots-Tag"], "noindex, nofollow")
        row = next(item for item in editor("GET", "/categories", 200)["items"] if item["id"] == cat["id"])
        fields = ("slug","title","parent_id","description","seo_title","seo_description","is_visible","sort_order")
        editor("PUT", "/categories/"+cat["id"], 200,
               {**{key:row[key] for key in fields},
                **{key:row[key] or "" for key in ("description","seo_title","seo_description")},
                "is_visible":False,"expected_version":row["category_version"]})
        for method in ("GET", "HEAD"):
            _, h = self.call(method, cat_cover, 404)
            self.assertEqual(h["X-Robots-Tag"], "noindex, nofollow")
        editor("PUT", "/settings/logo", 200,
               {**logo_config,"expected_version":updated["version"],"asset_id":None})
        self.call("GET", logo, 404)
        xml, _ = self.call("GET", "/sitemap.xml", 200)
        self.assertNotIn((self.origin+article).encode(), xml)
