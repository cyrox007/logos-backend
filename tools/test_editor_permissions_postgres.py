"""Actual local HTTPS role and user-management contract, synthetic accounts only."""
import json
import os
import ssl
from http.cookies import SimpleCookie
from unittest import TestCase
from urllib.error import HTTPError
from urllib.request import build_opener, HTTPSHandler, ProxyHandler, Request
from urllib.parse import urlsplit
from uuid import uuid4

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from components.auth.editor_admin import bootstrap_admin
from components.auth.editor_sessions import set_editor_password, issue_after_verified_login


class RoleContract(TestCase):
    def test_role_boundaries_and_session_management(self):
        target = make_url(os.environ["LOGOS_EDITOR_TEST_DSN"])
        origin = os.environ["LOGOS_EDITOR_TEST_HTTPS"]
        self.assertEqual(target.host, "127.0.0.1")
        self.assertTrue(target.database.endswith("_test"))
        self.assertEqual(urlsplit(origin).hostname, "127.0.0.1")
        self.assertEqual(urlsplit(origin).scheme, "https")
        engine = create_engine(target)
        self.addCleanup(engine.dispose)
        prefix = uuid4().hex[:12]
        admin, legacy = uuid4(), uuid4()
        menu_root, menu_hidden = uuid4(), uuid4()
        password = "stand-only-test-passphrase"
        ids = [admin, legacy]
        with Session(engine) as db, db.begin():
            for uid in ids:
                db.execute(text("""INSERT INTO users(uid,phone,email,password,firstname,surname,patronymic,
                    monc,holy_orders,role,user_image,status,register_date,is_deleted)
                    VALUES(:id,:phone,:email,'fixture-only','Тест редакции','','',false,false,
                           999,'fixture','offline',now(),false)"""),
                           {"id": uid, "phone": str(uid), "email": f"{uid}@example.test"})
                db.execute(text("INSERT INTO editor_grants(user_uid) VALUES(:uid)"), {"uid": uid})
            for uid, slug, visible in [(menu_root, prefix+'-rubric', True), (menu_hidden, prefix+'-hidden', False)]:
                db.execute(text("INSERT INTO categories(id,slug,title,is_visible) VALUES(:id,:slug,'Рубрика стенда',:visible)"), {"id":uid,"slug":slug,"visible":visible})
            bootstrap_admin(db, admin)
            admin_token = issue_after_verified_login(db, admin)
            legacy_token = issue_after_verified_login(db, legacy)
        def cleanup():
            with engine.begin() as conn:
                conn.execute(text("DELETE FROM pages WHERE slug=:prefix"), {"prefix":prefix})
                conn.execute(text("DELETE FROM categories WHERE id=ANY(:ids)"), {"ids":[menu_root,menu_hidden]})
                conn.execute(text("DELETE FROM publications WHERE slug LIKE :prefix"), {"prefix": prefix+"-%"})
                conn.execute(text("DELETE FROM editor_admin_audit WHERE actor_uid=ANY(:ids) OR target_uid=ANY(:ids)"), {"ids": ids})
                conn.execute(text("DELETE FROM users WHERE uid=ANY(:ids)"), {"ids": ids})
        self.addCleanup(cleanup)
        opener = build_opener(ProxyHandler({}), HTTPSHandler(context=ssl.create_default_context(cafile=os.environ["LOGOS_EDITOR_TEST_CERT"])))

        def call(method, path, status, token=None, body=None, source=origin):
            headers = {"Origin": source}
            if token:
                headers["Cookie"] = "__Secure-logos-editor=" + token
            data = None
            if body is not None:
                data = json.dumps(body).encode()
                headers["Content-Type"] = "application/json"
            req = Request(origin + "/api/editor" + path, method=method, headers=headers, data=data)
            try:
                response = opener.open(req, timeout=5)
            except HTTPError as exc:
                response = exc
            with response:
                raw = response.read()
                self.assertEqual(response.status, status, (method, path, raw))
                self.assertNotIn(password.encode(), raw)
                self.assertNotIn(b"password_digest", raw)
                self.assertNotIn(b"token_digest", raw)
                self.assertEqual(response.headers.get("Cache-Control"), "no-store")
                return response.headers, json.loads(raw) if raw else None

        def create(name, role):
            _, result = call("POST", "/users", 200, admin_token,
                             {"role": role, "name": name, "login": prefix+"-"+role, "password": password})
            uid = __import__("uuid").UUID(result["uid"])
            ids.append(uid)
            return uid

        def login(role, phrase=password):
            headers, _ = call("POST", "/session/password", 204,
                              body={"login": prefix+"-"+role, "password": phrase})
            return SimpleCookie(headers["Set-Cookie"])["__Secure-logos-editor"].value

        call("GET", "/me", 401)
        _, legacy_context = call("GET", "/me", 200, legacy_token)
        self.assertEqual(legacy_context["role"], "editor")
        self.assertIn("publish", legacy_context["permissions"])
        call("GET", "/users", 403, legacy_token)
        call("POST", "/users", 403, legacy_token, {"role":"author","name":"X","login":"abc","password":password})
        _, admin_context = call("GET", "/me", 200, admin_token)
        self.assertIn("users", admin_context["permissions"])
        call("GET","/settings",401)
        call("GET","/settings",403,legacy_token)
        _, original = call("GET","/settings",200,admin_token)
        changed = {**original["values"],"site_name":"Логос тест","contact_email":"fixture@example.test",
                   "menu":[{"label":"Тестовая страница","path":"/info/"+prefix}],"home_featured_ids":["5b82b7bf-0463-4f27-9c38-31cffc8dfcc0"]}
        settings_payload={"expected_version":original["version"],"values":changed}
        call("PUT","/settings",403,legacy_token,settings_payload)
        call("PUT","/settings",422,admin_token,{**settings_payload,"values":{**changed,"menu":[{"label":"Чужой сайт","path":"https://example.test/"}]}})
        _, saved=call("PUT","/settings",200,admin_token,settings_payload)
        call("PUT","/settings",409,admin_token,settings_payload)
        def public(path, status, token=None):
            headers={"Cookie":"__Secure-logos-editor="+token} if token else {}
            try:
                result=opener.open(Request(origin+"/api/public/v1/sites/logos"+path,headers=headers),timeout=5)
            except HTTPError as exc:
                result=exc
            with result:
                self.assertEqual(result.status,status)
                return json.loads(result.read())
        exposed=public("/settings",200)["settings"]
        self.assertNotIn("editorial_review_required",exposed)
        self.assertEqual(exposed["site_name"],"Логос тест")
        root_links=[{"label":r["title"],"path":"/catalog/"+r["slug"]} for r in public("/categories",200)["items"] if r["parent_id"] is None]
        self.assertIn({"label":"Рубрика стенда","path":"/catalog/"+prefix+"-rubric"},root_links)
        self.assertNotIn("/catalog/"+prefix+"-hidden",[r["path"] for r in root_links])
        self.assertEqual(exposed["menu"],root_links)
        self.assertEqual(public("/settings",200,admin_token)["settings"],exposed)
        self.assertEqual(public("/settings",200,legacy_token)["settings"],exposed)
        self.assertEqual(call("GET","/settings",200,admin_token)[1]["values"]["menu"],changed["menu"])
        self.assertEqual(exposed["featured_materials"][0]["slug"],"stable-fixture")
        # Counter is optional, inert by default and changed only by the existing
        # administrator CAS. No custom scripts, IDs in URL form, or old-client loss.
        self.assertIsNone(exposed["metrica_counter_id"])
        enabled={**changed,"metrica_counter_id":"123456789"}
        candidate={"expected_version":saved["version"],"values":enabled}
        call("PUT","/settings",401,body=candidate)
        call("PUT","/settings",403,legacy_token,candidate)
        call("PUT","/settings",403,admin_token,candidate,source="https://elsewhere.test")
        for invalid in ("", "0", "0123", "123.4", "12 34", "12345678901", "https://mc.yandex.ru/12", "<script>", 123, True, {}):
            call("PUT","/settings",422,admin_token,{**candidate,"values":{**enabled,"metrica_counter_id":invalid}})
        _, configured=call("PUT","/settings",200,admin_token,candidate)
        self.assertEqual(configured["values"]["metrica_counter_id"],"123456789")
        self.assertEqual(public("/settings",200)["settings"]["metrica_counter_id"],"123456789")
        call("PUT","/settings",409,admin_token,candidate)
        legacy_values={key:value for key,value in enabled.items() if key!="metrica_counter_id"}
        _, retained=call("PUT","/settings",200,admin_token,{"expected_version":configured["version"],"values":legacy_values})
        self.assertEqual(retained["values"]["metrica_counter_id"],"123456789")
        self.assertEqual(public("/settings",200)["settings"]["metrica_counter_id"],"123456789")
        call("PUT","/settings",409,admin_token,{"expected_version":configured["version"],"values":{**enabled,"metrica_counter_id":None}})
        _, saved=call("PUT","/settings",200,admin_token,{"expected_version":retained["version"],"values":{**enabled,"metrica_counter_id":None}})
        self.assertIsNone(public("/settings",200)["settings"]["metrica_counter_id"])
        self.assertNotIn("editorial_review_required",public("/settings",200)["settings"])
        self.assertNotIn("home_featured_ids",public("/settings",200)["settings"])
        info={"slug":prefix,"title":"Информация","seo_title":"","seo_description":"","text":"Только синтетические данные","is_published":False,"expected_version":0}
        call("PUT","/pages",403,legacy_token,info)
        _, stored=call("PUT","/pages",200,admin_token,info)
        public("/pages/"+prefix,404)
        _, published_page=call("PUT","/pages",200,admin_token,{**info,"expected_version":1,"is_published":True})
        self.assertEqual(public("/pages/"+prefix,200)["item"]["paragraphs"],[info["text"]])
        self.assertEqual(public("/settings",200)["settings"]["menu"],changed["menu"]+root_links)
        call("PUT","/pages",409,admin_token,{**info,"expected_version":1})
        call("PUT","/pages",200,admin_token,{**info,"expected_version":2})
        public("/pages/"+prefix,404)
        call("PUT","/settings",200,admin_token,{"expected_version":saved["version"],"values":original["values"]})
        # Logo uses explicit immutable public image copy, never the private original URL.
        from components.editorial_media import prepare_editor_image,store_editor_image,media_usage
        from io import BytesIO
        from PIL import Image
        logo_bytes=BytesIO(); Image.new("RGB",(2,2)).save(logo_bytes,format="PNG")
        with Session(engine) as db,db.begin():
            logo_id=store_editor_image(db,prepare_editor_image(logo_bytes.getvalue(),"image/png","logo-fixture.png"))["id"]
        self.addCleanup(lambda:self._cleanup_logo_asset(engine,logo_id))
        _, latest_config=call("GET","/settings",200,admin_token)
        logo_payload={"expected_version":latest_config["version"],"asset_id":logo_id,"confirm_public":True,"alt":"Логотип стенда"}
        call("PUT","/settings/logo",422,admin_token,{**logo_payload,"confirm_public":False})
        _, logo_settings=call("PUT","/settings/logo",200,admin_token,logo_payload)
        logo=public("/settings",200)["settings"]["logo_image"]
        self.assertNotIn(logo_id,logo["url"])
        with opener.open(Request(origin+logo["url"]),timeout=5) as response:
            self.assertEqual(response.status,200);self.assertEqual(response.headers["Content-Type"],"image/png")
        with Session(engine) as db:
            self.assertTrue(media_usage(db,__import__("uuid").UUID(logo_id))["site_logo"])
        call("PUT","/settings/logo",200,admin_token,{**logo_payload,"expected_version":logo_settings["version"],"asset_id":None})
        self.assertNotIn("logo_image",public("/settings",200)["settings"])
        with self.assertRaises(HTTPError) as removed:
            opener.open(Request(origin+logo["url"]),timeout=5)
        self.assertEqual(removed.exception.code,404)
        call("POST", "/users", 403, admin_token, {"role":"author","name":"X","login":"abc","password":password}, source="https://elsewhere.test")
        author, corrector = create("Тест автор", "author"), create("Тест корректор", "corrector")
        _, users = call("GET", "/users", 200, admin_token)
        self.assertTrue({str(author), str(corrector)} <= {row["uid"] for row in users["items"]})
        self.assertTrue(all("email" not in row and "phone" not in row for row in users["items"]))
        author_token, corrector_token = login("author"), login("corrector")
        _, own = call("POST", "/drafts", 201, author_token, {"slug":prefix+"-own","title":"Свой"})
        _, other = call("POST", "/drafts", 201, legacy_token, {"slug":prefix+"-foreign","title":"Чужой"})
        own_path, foreign_path = "/drafts/"+own["publication_id"], "/drafts/"+other["publication_id"]
        _, own_list = call("GET", "/materials", 200, author_token)
        self.assertEqual({row["publication_id"] for row in own_list["items"]}, {own["publication_id"]})
        call("GET", foreign_path, 404, author_token)
        call("GET", foreign_path + "/revisions", 404, author_token)
        call("GET", "/materials?publication_id="+other["publication_id"], 404, author_token)
        payload = {"expected_version":0,"title":"Версия","content":"<p>Текст</p>"}
        call("PUT", foreign_path, 404, author_token, payload)
        call("PUT", own_path, 200, author_token, payload)
        call("POST", own_path+"/publish", 403, author_token, {"expected_version":1})
        call("GET", "/media", 403, author_token)
        call("POST", "/categories", 403, author_token, {"slug":prefix,"title":"Рубрика"})
        call("GET", "/categories", 403, author_token)
        call("GET", "/categories", 403, corrector_token)
        call("PUT", "/categories/"+own["publication_id"], 403, author_token, {})
        call("DELETE", "/categories/"+own["publication_id"], 403, corrector_token, {})
        call("GET", "/categories", 200, legacy_token)
        call("GET", foreign_path, 200, corrector_token)
        call("POST", foreign_path+"/publish", 403, corrector_token, {"expected_version":0})
        call("POST", "/drafts", 403, corrector_token, {"slug":prefix+"-denied","title":"Нет"})
        call("POST", "/users/"+str(admin), 403, admin_token, {"action":"role","role":"author"})
        call("POST", "/users/"+str(author), 422, admin_token, {"action":"role","role":"admin"})
        _, sessions = call("GET", "/users/"+str(author)+"/sessions", 200, admin_token)
        self.assertEqual(len(sessions["items"]), 1)
        self.assertNotIn(author_token, json.dumps(sessions))
        call("DELETE", "/users/"+str(author)+"/sessions/"+sessions["items"][0]["id"], 200, admin_token)
        call("GET", "/me", 401, author_token)
        author_token = login("author")
        call("POST", "/users/"+str(author), 200, admin_token, {"action":"block","blocked":True})
        call("GET", "/me", 401, author_token)
        call("POST", "/session/password", 401, body={"login":prefix+"-author","password":password})
        call("POST", "/users/"+str(author), 200, admin_token, {"action":"block","blocked":False})
        author_token = login("author")
        call("POST", "/users/"+str(author), 200, admin_token, {"action":"role","role":"corrector"})
        call("GET", "/me", 401, author_token)
        # Password update revokes all current sessions; no data is returned.
        call("POST", "/users/"+str(corrector), 200, admin_token,
             {"action":"password","login":prefix+"-corrector","password":"new-synthetic-passphrase"})
        call("GET", "/me", 401, corrector_token)
        _, audit = call("GET", "/audit", 200, admin_token)
        self.assertIn("password", [row["action"] for row in audit["items"]])
        call("GET", "/audit", 403, legacy_token)

    @staticmethod
    def _cleanup_logo_asset(engine,uid):
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM site_logo_snapshot WHERE source_asset_id=:id"),{"id":uid})
            conn.execute(text("DELETE FROM media_assets WHERE id=:id"),{"id":uid})
