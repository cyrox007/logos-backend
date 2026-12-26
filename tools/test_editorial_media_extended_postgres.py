"""L11 real local HTTPS media lifecycle contract (only synthetic fixtures)."""
import json
import os
import ssl
from io import BytesIO
from unittest import TestCase
from urllib.error import HTTPError
from urllib.request import build_opener, HTTPSHandler, ProxyHandler, Request
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from PIL import Image
from pypdf import PdfWriter
from pypdf.annotations import Text as PdfTextAnnotation
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
from sqlalchemy.engine import make_url

from components.auth.editor_sessions import issue_after_verified_login
from components.editorial_media import prepare_editor_image


class ExtendedMedia(TestCase):
    def test_typed_files_public_snapshots_usage_and_visibility(self):
        target = make_url(os.environ["LOGOS_EDITOR_TEST_DSN"])
        origin = os.environ["LOGOS_EDITOR_TEST_HTTPS"]
        self.assertEqual(target.host,"127.0.0.1")
        self.assertTrue(target.database.endswith("_test"))
        self.assertEqual(urlsplit(origin).hostname,"127.0.0.1")
        self.assertEqual(urlsplit(origin).scheme,"https")
        engine = create_engine(target)
        self.addCleanup(engine.dispose)
        uid, author = uuid4(), uuid4()
        prefix = uuid4().hex[:12]
        assets = []
        categories = []
        with Session(engine) as db, db.begin():
            for user in (uid,author):
                db.execute(text("""INSERT INTO users(uid,phone,email,password,firstname,surname,patronymic,
                    monc,holy_orders,role,user_image,status,register_date,is_deleted)
                    VALUES(:id,:phone,:email,'fixture-only','Тест','','',false,false,999,'fixture','offline',now(),false)"""),
                    {"id":user,"phone":str(user),"email":f"{user}@example.test"})
            db.execute(text("INSERT INTO editor_grants(user_uid,editor_role) VALUES(:uid,'editor'),(:author,'author')"),{"uid":uid,"author":author})
            token = issue_after_verified_login(db,uid)
            author_token = issue_after_verified_login(db,author)
        def cleanup():
            with engine.begin() as conn:
                conn.execute(text("DELETE FROM publications WHERE slug LIKE :prefix"),{"prefix":prefix+"-%"})
                conn.execute(text("DELETE FROM categories WHERE id=ANY(:ids)"),{"ids":categories})
                conn.execute(text("DELETE FROM media_assets WHERE id=ANY(:ids)"),{"ids":assets})
                conn.execute(text("DELETE FROM users WHERE uid IN (:uid,:author)"),{"uid":uid,"author":author})
        self.addCleanup(cleanup)
        opener = build_opener(ProxyHandler({}),HTTPSHandler(context=ssl.create_default_context(cafile=os.environ["LOGOS_EDITOR_TEST_CERT"])))

        def call(method,path,status,body=None,credential=token,raw=None,headers=None):
            h = {"Origin":origin}
            if credential:
                h["Cookie"]="__Secure-logos-editor="+credential
            h.update(headers or {})
            if body is not None:
                raw=json.dumps(body).encode()
                h["Content-Type"]="application/json"
            try:
                result=opener.open(Request(origin+path,method=method,data=raw,headers=h),timeout=10)
            except HTTPError as exc:
                result=exc
            with result:
                data=result.read()
                self.assertEqual(result.status,status,(method,path,data[:300]))
                if result.headers.get("Content-Type","").startswith("application/json"):
                    data=json.loads(data)
                return result.headers,data
        base="/api/editor"
        public="/api/public/v1/sites/logos"
        image=BytesIO()
        Image.new("RGB",(4,3),"green").save(image,format="WEBP",lossless=True)
        webp=image.getvalue()
        writer=PdfWriter()
        writer.add_blank_page(width=100,height=100)
        pdf=BytesIO()
        writer.write(pdf)
        raw_pdf=pdf.getvalue()
        # Real accepted types and format mismatch; PDF never used as an image.
        def upload(mime,raw,name,status=201,credential=token):
            _,data=call("POST",base+"/media",status,credential=credential,raw=raw,
                        headers={"Content-Type":mime,"X-Logos-Filename":name})
            if status==201:
                assets.append(UUID(data["id"]))
            return data
        upload("image/webp",b"not an image",prefix+"-invalid.webp",422)
        upload("application/pdf",b"not PDF",prefix+"-invalid.pdf",422)
        interactive=PdfWriter()
        interactive.add_blank_page(width=100,height=100)
        interactive.add_annotation(0, PdfTextAnnotation(text="fixture", rect=(0,0,10,10)))
        interactive_bytes=BytesIO()
        interactive.write(interactive_bytes)
        upload("application/pdf",interactive_bytes.getvalue(),prefix+"-interactive.pdf",422)
        item=upload("image/webp",webp,prefix+"-cover.webp")
        pdf_item=upload("application/pdf",raw_pdf,prefix+"-scan.pdf")
        disposable=upload("image/webp",webp,prefix+"-unused.webp")
        upload("image/webp",webp,prefix+"-denied.webp",403,author_token)
        asset=base+"/media/"+item["id"]
        doc=base+"/media/"+pdf_item["id"]
        unused=base+"/media/"+disposable["id"]
        _,meta=call("PUT",asset+"/metadata",200,{"expected_version":0,"alt_text":"Обложка","rights_holder":"Тестовый правообладатель","source_note":prefix})
        self.assertEqual(meta["metadata_version"],1)
        call("PUT",asset+"/metadata",409,{"expected_version":0,"alt_text":"Не применится","rights_holder":"","source_note":""})
        _,search=call("GET",base+"/media?q="+prefix,200)
        self.assertEqual({row["id"] for row in search["items"]},{item["id"],pdf_item["id"],disposable["id"]})
        h,download=call("GET",doc+"/download",200)
        self.assertTrue(h["Content-Disposition"].startswith("attachment"))
        self.assertEqual(h["Content-Type"],"application/octet-stream")
        self.assertEqual(download,raw_pdf)
        call("GET",doc+"/preview",404)
        call("GET",doc+"/download",403,credential=author_token)
        call("GET",doc+"/download",401,credential=None)
        _,usage=call("GET",unused+"/usage",200)
        self.assertFalse(any(usage.values()))
        call("DELETE",unused+"/remove",200,{"expected_version":0})
        call("GET",unused+"/preview",404)
        # Cover-only edit is one draft version, not a public change.
        _,draft=call("POST",base+"/drafts",201,{"slug":prefix+"-article","title":"Материал"})
        path=base+"/drafts/"+draft["publication_id"]
        old={"expected_version":0,"title":"Материал","content":"<p>Тело</p>","cover_asset_id":pdf_item["id"]}
        call("PUT",path,422,old)
        _,saved=call("PUT",path,200,{**old,"cover_asset_id":item["id"]})
        self.assertEqual(saved["version"],1)
        self.assertEqual(saved["cover_asset_id"],item["id"])
        call("GET",public+"/publications/"+prefix+"-article",404,credential=None)
        call("POST",path+"/publish",422,{"expected_version":1})
        call("POST",path+"/publish",200,{"expected_version":1,"include_images":True})
        _,live=call("GET",public+"/publications/"+prefix+"-article",200,credential=None)
        cover=live["item"]["cover_image"]
        self.assertEqual(cover["alt"],"Обложка")
        self.assertNotIn(item["id"],cover["url"])
        h,body=call("GET",cover["url"],200,credential=None)
        self.assertEqual(h["Content-Type"],"image/webp")
        self.assertEqual(body,prepare_editor_image(webp,"image/webp",prefix+".webp")[3])
        _,usage=call("GET",asset+"/usage",200)
        self.assertTrue(usage["snapshots"] and usage["draft_history"] and usage["published_history"])
        call("DELETE",asset+"/remove",409,{"expected_version":1})
        _,changed=call("PUT",path,200,{"expected_version":1,"title":"Материал","content":"<p>Тело</p>","cover_asset_id":None})
        self.assertEqual(changed["version"],2)
        _,still=call("GET",public+"/publications/"+prefix+"-article",200,credential=None)
        self.assertEqual(still["item"]["cover_image"],cover)
        call("POST",path+"/publish",200,{"expected_version":2,"expected_state_version":1})
        _,without=call("GET",public+"/publications/"+prefix+"-article",200,credential=None)
        self.assertNotIn("cover_image",without["item"])
        call("GET",cover["url"],404,credential=None)
        call("DELETE",asset+"/remove",409,{"expected_version":1})
        # Explicit category copy; stale version and unconfirmed changes rejected.
        _,cat=call("POST",base+"/categories",201,{"slug":prefix+"-rubric","title":"Рубрика"})
        categories.append(UUID(cat["id"]))
        endpoint=base+"/categories/"+cat["id"]+"/cover"
        payload={"expected_version":0,"asset_id":item["id"],"alt":"Обложка рубрики","confirm_public":True}
        call("POST",endpoint,422,{**payload,"confirm_public":False})
        call("POST",endpoint,200,payload)
        call("POST",endpoint,409,payload)
        _,rubrics=call("GET",public+"/categories",200,credential=None)
        row=next(row for row in rubrics["items"] if row["id"]==cat["id"])
        rub_cover=row["cover_image"]
        call("GET",rub_cover["url"],200,credential=None)
        call("POST",endpoint,200,{**payload,"expected_version":1,"asset_id":None})
        call("GET",rub_cover["url"],404,credential=None)
