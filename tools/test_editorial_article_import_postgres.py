"""Direct article import over actual local HTTPS/PostgreSQL, synthetic only."""
import hashlib
import json
import os
import ssl
from io import BytesIO
from concurrent.futures import ThreadPoolExecutor
from alembic import command
from alembic.config import Config
from sqlalchemy.exc import DBAPIError
from unittest import TestCase
from urllib.error import HTTPError
from urllib.request import build_opener, HTTPSHandler, ProxyHandler, Request
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from PIL import Image
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
from sqlalchemy.engine import make_url
from components.auth.editor_sessions import issue_after_verified_login
from components.editorial_media import prepare_editor_image


class ArticleImport(TestCase):
    def test_owner_bound_private_atomic_import(self):
        target = make_url(os.environ['LOGOS_EDITOR_TEST_DSN'])
        origin = os.environ['LOGOS_EDITOR_TEST_HTTPS']
        self.assertEqual(target.host,'127.0.0.1')
        self.assertTrue(target.database.endswith('_test'))
        self.assertEqual((urlsplit(origin).scheme,urlsplit(origin).hostname),('https','127.0.0.1'))
        engine = create_engine(target)
        self.addCleanup(engine.dispose)
        users = [uuid4() for _ in range(3)]
        prefix = 'import-'+uuid4().hex[:12]
        assets = []
        with Session(engine) as db, db.begin():
            tokens = []
            for uid,role in zip(users,['admin','admin','editor']):
                db.execute(text("""INSERT INTO users(uid,phone,email,password,firstname,surname,patronymic,
                  monc,holy_orders,role,user_image,status,register_date,is_deleted)
                  VALUES(:id,:phone,:email,'fixture-only','Тест','','',false,false,999,'fixture','offline',now(),false)"""),
                  {'id':uid,'phone':str(uid),'email':f'{uid}@example.test'})
                db.execute(text('INSERT INTO editor_grants(user_uid,editor_role) VALUES(:uid,:role)'),{'uid':uid,'role':role})
                tokens.append(issue_after_verified_login(db,uid))
        category = None
        def cleanup():
            with engine.begin() as conn:
                conn.execute(text('DELETE FROM editor_article_imports WHERE owner_uid=ANY(:ids)'),{'ids':users})
                conn.execute(text('DELETE FROM publications WHERE slug LIKE :prefix'),{'prefix':prefix+'-%'})
                conn.execute(text('DELETE FROM media_assets WHERE original_name LIKE :prefix'),{'prefix':prefix+'-%'})
                if category:
                    conn.execute(text('DELETE FROM categories WHERE id=:id'),{'id':UUID(category)})
                conn.execute(text('DELETE FROM users WHERE uid=ANY(:ids)'),{'ids':users})
        self.addCleanup(cleanup)
        opener = build_opener(ProxyHandler({}),HTTPSHandler(context=ssl.create_default_context(cafile=os.environ['LOGOS_EDITOR_TEST_CERT'])))
        def call(method,path,expected,body=None,token=tokens[0],raw=None,mime=None,request_origin=origin):
            headers={'Origin':request_origin}
            if token: headers['Cookie']='__Secure-logos-editor='+token
            if body is not None: raw=json.dumps(body).encode();mime='application/json'
            if mime: headers['Content-Type']=mime
            try:
                response=opener.open(Request(origin+path,method=method,data=raw,headers=headers),timeout=30)
            except HTTPError as exc:
                response=exc
            with response:
                value=response.read()
                self.assertEqual(response.status,expected,(method,path,response.status,value[:300]))
                return json.loads(value) if response.headers.get('Content-Type','').startswith('application/json') else value
        base='/api/editor'; route=base+'/article-imports'; public='/api/public/v1/sites/logos/publications/'
        category=call('POST',base+'/categories',201,{'slug':prefix+'-rubric','title':'Стендовая рубрика','parent_id':None})['id']
        def packet(count, suffix):
            files={}; rows=[]; chunks=['<h2 id="intro">Статья</h2><p id="ref">Текст <sup><a href="#note">1</a></sup></p>']
            for i in range(count):
                b=BytesIO();Image.new('RGB',(16,16),(i,123,200)).save(b,format='PNG');raw=b.getvalue()
                key=f'i{i+1}'; files[key]=raw
                name=f'{prefix}-{suffix}-{key}.png'
                rows.append({'key':key,'name':name,'mime_type':'image/png','size_bytes':len(raw),'sha256':hashlib.sha256(raw).hexdigest()})
                chunks.append(f'<figure><img src="/api/editor/import-media/{key}" alt="Иллюстрация {i+1}"><figcaption>Источник</figcaption></figure>')
            chunks.extend(['<table data-logos-block="table"><tbody><tr><td>Ячейка</td></tr></tbody></table>',
                           '<ol><li id="note"><a href="https://example.test/a@b" data-logos-citation="true">Источник</a> <a href="https://docs.google.com/document/d/synthetic-fixture" data-logos-citation="true">Ссылка для проверки редактором</a> <a href="#ref">Назад</a></li></ol>'])
            return {'uid':str(uuid4()),'slug':prefix+'-'+suffix,'category_id':category,'title':'Синтетическая статья','content':''.join(chunks),'images':rows},files
        def count_media():
            with engine.connect() as conn:
                return conn.scalar(text('SELECT count(*) FROM media_assets WHERE original_name LIKE :p'),{'p':prefix+'-%'})
        p,files=packet(13,'one');uid=p['uid'];entry=route+'/'+uid
        call('POST',route,401,p,token=None)
        call('POST',route,403,p,token=tokens[2])
        call('POST',route,403,p,request_origin='https://evil.example.test')
        for bad in ['<script>x</script>', '<img src="https://example.test/a.png" alt="x">', '<a href="https://@example.test/" data-logos-citation="true">x</a>', '<p id="dup"></p><p id="dup"></p>', '<p><a href="#missing">x</a></p>', '<p onclick="evil()">x</p>']:
            broken=dict(p,content=p['content']+bad)
            self.assertEqual(call('POST',route,422,broken)['code'],'import_invalid')
        self.assertEqual(call('POST',route,201,p)['status'],'uploading')
        self.assertEqual(call('POST',route,200,p),call('GET',entry,200))
        self.assertEqual(call('GET',entry,404,token=tokens[1])['code'],'import_not_found')
        call('POST',route,404,p,token=tokens[1]);call('POST',entry+'/complete',404,token=tokens[1]);call('DELETE',entry,404,token=tokens[1])
        self.assertEqual(call('POST',route,409,dict(p,title='Changed'))['code'],'import_conflict')
        self.assertEqual(call('POST',entry+'/complete',409)['code'],'import_incomplete')
        call('PUT',entry+'/images/i1',404,raw=files['i1'],mime='image/png',token=tokens[1])
        call('PUT',entry+'/images/i1',422,raw=files['i1']+b'x',mime='image/png')
        call('PUT',entry+'/images/i999',422,raw=files['i1'],mime='image/png')
        call('PUT',entry+'/images/i1',415,raw=files['i1'],mime='application/pdf')
        self.assertEqual(count_media(),0)
        for key,raw in files.items():
            state=call('PUT',entry+'/images/'+key,200,raw=raw,mime='image/png')
            if key=='i1':
                with ThreadPoolExecutor(2) as pool:
                    results=list(pool.map(lambda _:call('PUT',entry+'/images/'+key,200,raw=raw,mime='image/png'),range(2)))
                self.assertEqual(results,[state,state])
        self.assertEqual(count_media(),0)
        call('GET',public+p['slug'],404)
        # Force slug conflict after preflight: all staged bytes must survive rollback.
        rival=call('POST',base+'/drafts',201,{'uid':str(uuid4()),'slug':p['slug'],'title':'Rival','content':'<p>Rival</p>','category_id':category})
        self.assertEqual(call('POST',entry+'/complete',409)['code'],'import_conflict');self.assertEqual(count_media(),0)
        self.assertTrue(all(x['status']=='uploaded' for x in call('GET',entry,200)['images']))
        with engine.begin() as conn:conn.execute(text('DELETE FROM publications WHERE id=:id'),{'id':UUID(rival['publication_id'])})
        def finish(p,files):
            entry=route+'/'+p['uid']
            with ThreadPoolExecutor(2) as pool:
                results=list(pool.map(lambda _:call('POST',entry+'/complete',200), range(2)))
            completed=results[0];self.assertEqual(results,[completed,completed]);self.assertEqual(completed,call('GET',entry,200))
            self.assertEqual(completed['publication_id'],p['uid']);self.assertEqual(completed['version'],1)
            self.assertEqual(completed['status'],'completed');call('DELETE',entry,409)
            call('GET',public+p['slug'],404)
            draft=call('GET',base+'/drafts/'+p['uid'],200)
            self.assertEqual(draft['version'],1);self.assertIsNone(draft['published_version']);self.assertEqual(draft['content'].count('data-logos-editor-image'),len(files))
            want=p['content']
            mapping={x['key']:x for x in completed['images']}
            for index,row in enumerate(p['images']):
                receipt=mapping[row['key']];aid=receipt['asset_id'];assets.append(aid)
                data=call('GET',base+'/media/'+aid+'/preview',200)
                norm=prepare_editor_image(files[row['key']],'image/png',row['name'])[3]
                self.assertEqual(data,norm);self.assertEqual(hashlib.sha256(data).hexdigest(),receipt['normalized_sha256'])
                want=want.replace(f'src="/api/editor/import-media/{row["key"]}"',f'data-logos-editor-image="{aid}"')
            self.assertEqual(draft['content'],want)
            self.assertEqual(call('POST',route,200,p),completed)
        finish(p,files)
        for count,suffix in [(11,'two'),(46,'three')]:
            p,files=packet(count,suffix);entry=route+'/'+p['uid'];call('POST',route,201,p)
            before=count_media()
            for key,raw in files.items():call('PUT',entry+'/images/'+key,200,raw=raw,mime='image/png')
            self.assertEqual(count_media(),before);finish(p,files)
        self.assertEqual(count_media(),70);self.assertEqual(len(set(assets)),70)
        p,files=packet(1,'discard');entry=route+'/'+p['uid'];call('POST',route,201,p)
        call('PUT',entry+'/images/i1',200,raw=files['i1'],mime='image/png')
        call('DELETE',entry,204);call('GET',entry,404);self.assertEqual(count_media(),70)
        # Expiry releases reserved bytes and cannot create or publish a draft.
        p,files=packet(1,'expiry');entry=route+'/'+p['uid'];call('POST',route,201,p)
        call('PUT',entry+'/images/i1',200,raw=files['i1'],mime='image/png')
        with engine.begin() as conn:
            conn.execute(text("UPDATE editor_article_imports SET expires_at=now()-interval '1 second' WHERE id=:id"),{'id':UUID(p['uid'])})
        call('GET',entry,404);call('GET',public+p['slug'],404);self.assertEqual(count_media(),70)
        with engine.connect() as conn:
            self.assertEqual(conn.scalar(text('SELECT count(*) FROM editor_article_import_images WHERE image_bytes IS NOT NULL AND import_id IN (SELECT id FROM editor_article_imports WHERE owner_uid=:id)'),{'id':users[0]}),0)
            self.assertEqual(conn.scalar(text('SELECT count(*) FROM publications WHERE slug LIKE :p AND draft_version=1 AND NOT is_published'),{'p':prefix+'-%'}),3)

        # Fill the isolated byte budget using bounded synthetic DB fixtures.
        # Capacity counts staged bytes as well as existing private media, for
        # both ordinary uploads and import uploads, without materializing 64MiB
        # in the HTTP process. Filler is never rendered or published.
        p,files=packet(2,'quota');entry=route+'/'+p['uid'];call('POST',route,201,p)
        state=call('PUT',entry+'/images/i1',200,raw=files['i1'],mime='image/png')
        reserved=state['images'][0]['normalized_bytes']
        with engine.begin() as conn:
            used=conn.scalar(text('SELECT COALESCE(sum(size_bytes),0) FROM media_assets WHERE private_image IS NOT NULL'))
            fill=64*1024*1024-int(used)-reserved
            self.assertGreater(fill,0)
            n=0
            while fill:
                size=min(4*1024*1024,fill);aid=uuid4();n+=1
                conn.execute(text("""INSERT INTO media_assets(id,storage_key,original_name,extension,mime_type,size_bytes,sha256,is_public,private_image)
                    VALUES(:id,:storage,:name,'png','image/png',:size,:digest,false,decode(repeat('00',:size),'hex'))"""),
                    {'id':aid,'storage':f'editor/private/{aid}','name':f'{prefix}-quota-filler-{n}.png','size':size,'digest':hashlib.sha256(bytes(size)).hexdigest()})
                fill-=size
        self.assertEqual(call('PUT',entry+'/images/i2',409,raw=files['i2'],mime='image/png')['code'],'import_quota')
        # The existing media upload must also reject because the reservation
        # occupies the last available bytes. Use direct request with filename.
        req=Request(origin+base+'/media',method='POST',data=files['i1'],headers={'Origin':origin,'Cookie':'__Secure-logos-editor='+tokens[0],
                  'Content-Type':'image/png','X-Logos-Filename':prefix+'-quota-probe.png'})
        with self.assertRaises(HTTPError) as failure: opener.open(req,timeout=10)
        self.assertEqual(failure.exception.status,409);failure.exception.close()
        call('DELETE',entry,204)
        with opener.open(req,timeout=10) as response:self.assertEqual(response.status,201)
        with engine.begin() as conn:
            conn.execute(text('DELETE FROM media_assets WHERE original_name LIKE :p OR original_name=:name'),{'p':prefix+'-quota-filler-%','name':prefix+'-quota-probe.png'})
        self.assertEqual(count_media(),70)

        # True downgrade refuses pending imports; after explicit discard,
        # committed drafts/media are ordinary existing records and survive.
        p,files=packet(1,'downgrade');entry=route+'/'+p['uid'];call('POST',route,201,p)
        call('PUT',entry+'/images/i1',200,raw=files['i1'],mime='image/png')
        cfg=Config('alembic.ini')
        with self.assertRaises(DBAPIError):
            command.downgrade(cfg,'logos_0021_initial_draft')
        self.assertEqual(call('GET',entry,200)['images'][0]['status'],'uploaded')
        call('DELETE',entry,204)
        try:
            command.downgrade(cfg,'logos_0021_initial_draft')
            self.assertEqual(count_media(),70)
            with engine.connect() as conn:
                self.assertEqual(conn.scalar(text('SELECT count(*) FROM publications WHERE slug LIKE :p AND draft_version=1 AND NOT is_published'),{'p':prefix+'-%'}),3)
        finally:
            command.upgrade(cfg,'head')
        self.assertEqual(count_media(),70)
