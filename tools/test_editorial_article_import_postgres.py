"""Direct article import over actual local HTTPS/PostgreSQL, synthetic only."""
import hashlib
import http.client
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
from components.auth.editor_sessions import issue_after_verified_login, revoke_editor_session
from components.editorial_media import prepare_editor_image
from tools.parallel_lane_fixture import full_scale_parallel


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
        auto_actor=object()
        def call(method,path,expected,body=None,token=tokens[0],raw=None,mime=None,request_origin=origin,expected_actor=auto_actor):
            headers={'Origin':request_origin}
            if token: headers['Cookie']='__Secure-logos-editor='+token
            if path.startswith('/api/editor/article-imports'):
                actor = str(users[tokens.index(token)]) if expected_actor is auto_actor and token in tokens else expected_actor
                if actor is not auto_actor and actor is not None:
                    headers['X-Logos-Import-Actor']=actor
            if body is not None: raw=json.dumps(body).encode();mime='application/json'
            if mime: headers['Content-Type']=mime
            try:
                response=opener.open(Request(origin+path,method=method,data=raw,headers=headers),timeout=30)
            except HTTPError as exc:
                response=exc
            with response:
                value=response.read()
                self.assertIn(response.status,expected if isinstance(expected,tuple) else (expected,),(method,path,response.status,value[:300]))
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
            if suffix == 'one':
                chunks.append(full_scale_parallel())
            return {'uid':str(uuid4()),'slug':prefix+'-'+suffix,'category_id':category,'title':'Синтетическая статья','content':''.join(chunks),'images':rows},files
        def count_media():
            with engine.connect() as conn:
                return conn.scalar(text('SELECT count(*) FROM media_assets WHERE original_name LIKE :p'),{'p':prefix+'-%'})
        def snapshot():
            # Exact owner-scoped database state, including staging bytes and
            # cancellation markers; synthetic fixtures only.
            with engine.connect() as conn:
                args={'owners':users,'prefix':prefix+'-%'}
                queries=(
                    'SELECT to_jsonb(t)::text FROM editor_article_imports t WHERE owner_uid=ANY(:owners) ORDER BY id',
                    'SELECT to_jsonb(t)::text FROM editor_article_import_images t WHERE import_id IN (SELECT id FROM editor_article_imports WHERE owner_uid=ANY(:owners)) ORDER BY import_id,key',
                    'SELECT to_jsonb(t)::text FROM editor_article_import_cancellations t WHERE owner_uid=ANY(:owners) ORDER BY owner_uid,import_id',
                    'SELECT to_jsonb(t)::text FROM publications t WHERE owner_uid=ANY(:owners) ORDER BY id',
                    'SELECT to_jsonb(t)::text FROM publication_draft_revisions t WHERE publication_id IN (SELECT id FROM publications WHERE owner_uid=ANY(:owners)) ORDER BY publication_id,version',
                    'SELECT to_jsonb(t)::text FROM media_assets t WHERE original_name LIKE :prefix ORDER BY id')
                return [conn.execute(text(q),args).scalars().all() for q in queries]
        # The old form froze A from /me, then a neighboring tab replaced the
        # shared browser cookie with administrator B. B owns legitimate staging
        # too: stale A calls must not execute even when B would have permission.
        frozen=call('GET',base+'/me',200)['uid'];self.assertEqual(frozen,str(users[0]))
        self.assertEqual(call('GET',base+'/me',200,token=tokens[1])['uid'],str(users[1]))
        stale,stale_files=packet(1,'stale-actor');stale_entry=route+'/'+stale['uid']
        b_packet,b_files=packet(1,'actor-b');b_entry=route+'/'+b_packet['uid']
        call('POST',route,201,b_packet,token=tokens[1])
        call('PUT',b_entry+'/images/i1',200,raw=b_files['i1'],mime='image/png',token=tokens[1])
        baseline=snapshot()
        for packet_value,entry_value,files_value in [(stale,stale_entry,stale_files),(b_packet,b_entry,b_files)]:
            operations=[('GET',route+'/current',{}),('GET',entry_value,{}),('POST',route,{'body':packet_value}),
                        ('PUT',entry_value+'/images/i1',{'raw':files_value['i1'],'mime':'image/png'}),
                        ('POST',entry_value+'/complete',{}),('POST',entry_value+'/cancel',{}),('DELETE',entry_value,{})]
            for method,path,kwargs in operations:
                answer=call(method,path,409,token=tokens[1],expected_actor=frozen,**kwargs)
                self.assertEqual(answer['code'],'import_actor_mismatch')
                self.assertNotIn(str(users[1]),json.dumps(answer))
                answer=call(method,path,422,token=tokens[1],expected_actor=None,**kwargs)
                self.assertEqual(answer['code'],'import_actor_required')
        self.assertEqual(snapshot(),baseline)
        self.assertEqual(call('POST',route,422,stale,expected_actor='not-a-uuid')['code'],'import_actor_required')
        # Duplicate headers are ambiguous even when both contain the true UID.
        endpoint=urlsplit(origin)
        duplicate=http.client.HTTPSConnection(endpoint.hostname,endpoint.port,timeout=10,
                    context=ssl.create_default_context(cafile=os.environ['LOGOS_EDITOR_TEST_CERT']))
        try:
            duplicate.putrequest('POST',stale_entry+'/cancel')
            for k,v in {'Origin':origin,'Cookie':'__Secure-logos-editor='+tokens[1],'Content-Length':'0'}.items():duplicate.putheader(k,v)
            duplicate.putheader('X-Logos-Import-Actor',str(users[1]));duplicate.putheader('X-Logos-Import-Actor',str(users[1]));duplicate.endheaders()
            with duplicate.getresponse() as resp:
                self.assertEqual(resp.status,422);self.assertEqual(json.loads(resp.read())['code'],'import_actor_required')
        finally:duplicate.close()
        # Actor mismatch is rejected before the large body is read, not merely
        # after a write: send headers but intentionally withhold the body.
        blocked=http.client.HTTPSConnection(endpoint.hostname,endpoint.port,timeout=5,
                    context=ssl.create_default_context(cafile=os.environ['LOGOS_EDITOR_TEST_CERT']))
        try:
            blocked.putrequest('POST',route)
            for k,v in {'Origin':origin,'Cookie':'__Secure-logos-editor='+tokens[1],
                        'X-Logos-Import-Actor':frozen,'Content-Type':'application/json','Content-Length':'1024'}.items():blocked.putheader(k,v)
            blocked.endheaders()
            with blocked.getresponse() as resp:
                self.assertEqual(resp.status,409);self.assertEqual(json.loads(resp.read())['code'],'import_actor_mismatch')
        finally:blocked.close()
        self.assertEqual(snapshot(),baseline)
        self.assertEqual(call('GET',b_entry,200,token=tokens[1])['images'][0]['status'],'uploaded')
        self.assertEqual(call('POST',b_entry+'/cancel',200,token=tokens[1])['status'],'cancelled')
        self.assertIsNone(call('GET',route+'/current',200,token=tokens[1]))
        self.assertEqual(count_media(),0)
        # Expired B staging must not even be cleaned by an old actor-A GET.
        expired,expired_files=packet(1,'expired-b');expired_entry=route+'/'+expired['uid']
        call('POST',route,201,expired,token=tokens[1])
        call('PUT',expired_entry+'/images/i1',200,raw=expired_files['i1'],mime='image/png',token=tokens[1])
        with engine.begin() as conn:
            conn.execute(text("UPDATE editor_article_imports SET expires_at=now()-interval '1 second' WHERE id=:id"),{'id':UUID(expired['uid'])})
        baseline=snapshot()
        self.assertEqual(call('GET',route+'/current',409,token=tokens[1],expected_actor=frozen)['code'],'import_actor_mismatch')
        self.assertEqual(snapshot(),baseline)
        self.assertIsNone(call('GET',route+'/current',200,token=tokens[1]))
        # Even with a correct frozen header, revoke the specific session after
        # request authentication and before the rest of the body is sent.
        revoked,revoked_files=packet(1,'revoked-body');revoked_body=json.dumps(revoked).encode()
        with Session(engine) as db,db.begin(): extra=issue_after_verified_login(db,users[0])
        pending=http.client.HTTPSConnection(endpoint.hostname,endpoint.port,timeout=10,
                    context=ssl.create_default_context(cafile=os.environ['LOGOS_EDITOR_TEST_CERT']))
        baseline=snapshot()
        try:
            pending.putrequest('POST',route)
            for k,v in {'Origin':origin,'Cookie':'__Secure-logos-editor='+extra,'X-Logos-Import-Actor':frozen,
                        'Content-Type':'application/json','Content-Length':str(len(revoked_body))}.items():pending.putheader(k,v)
            pending.endheaders();pending.send(revoked_body[:len(revoked_body)//2])
            with Session(engine) as db,db.begin():self.assertTrue(revoke_editor_session(db,extra))
            pending.send(revoked_body[len(revoked_body)//2:])
            with pending.getresponse() as resp:self.assertEqual(resp.status,401)
        finally:pending.close()
        self.assertEqual(snapshot(),baseline)
        p,files=packet(13,'one');uid=p['uid'];entry=route+'/'+uid
        self.assertIn(full_scale_parallel(), p['content'])
        call('POST',route,401,p,token=None)
        call('POST',route,403,p,token=tokens[2])
        call('POST',route,403,p,request_origin='https://evil.example.test')
        for bad in ['<script>x</script>', '<img src="https://example.test/a.png" alt="x">', '<a href="https://@example.test/" data-logos-citation="true">x</a>', '<p id="dup"></p><p id="dup"></p>', '<p><a href="#missing">x</a></p>', '<p onclick="evil()">x</p>']:
            broken=dict(p,content=p['content']+bad)
            self.assertEqual(call('POST',route,422,broken)['code'],'import_invalid')
        self.assertIsNone(call('GET',route+'/current',200))
        call('GET',route+'/current',401,token=None)
        call('GET',route+'/current',403,token=tokens[2])
        call('GET',route+'/current',403,request_origin='https://evil.example.test')
        self.assertEqual(call('POST',route,201,p)['status'],'uploading')
        current=call('GET',route+'/current',200)
        self.assertEqual(set(current),{'uid','status','images','expires_at','fingerprint'})
        self.assertEqual(current['uid'],uid);self.assertEqual(current['status'],'uploading')
        self.assertEqual(len(current['images']),13);self.assertTrue(current['expires_at'])
        self.assertEqual(current['fingerprint'],hashlib.sha256(json.dumps(p,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest())
        self.assertIsNone(call('GET',route+'/current',200,token=tokens[1]))
        self.assertEqual(call('POST',route,200,p),call('GET',entry,200))
        self.assertEqual(call('GET',entry,404,token=tokens[1])['code'],'import_not_found')
        call('POST',route,404,p,token=tokens[1]);call('POST',entry+'/complete',404,token=tokens[1]);call('DELETE',entry,404,token=tokens[1])
        self.assertEqual(call('POST',entry+'/cancel',200,token=tokens[1]),{'uid':uid,'status':'cancelled'})
        absent=str(uuid4());self.assertEqual(call('POST',route+'/'+absent+'/cancel',200,token=tokens[1]),{'uid':absent,'status':'cancelled'})
        self.assertEqual(call('GET',entry,200)['status'],'uploading')
        self.assertEqual(call('POST',route,409,p,token=tokens[1])['code'],'import_cancelled')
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
                self.assertEqual(call('GET',route+'/current',200)['images'],state['images'])
                call('POST',route,409,dict(p,uid=str(uuid4()),slug=prefix+'-second-open'))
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
            if p['slug'] == prefix+'-one':
                self.assertIn(full_scale_parallel(), draft['content']); self.assertEqual(draft['content'].count('↓'),21)
            self.assertEqual(call('POST',route,200,p),completed)
        finish(p,files)
        # All completed/no-op paths are still guarded before status lookups.
        baseline=snapshot()
        for method,path,kwargs in [('POST',route,{'body':p}),('POST',entry+'/complete',{}),
                                   ('POST',entry+'/cancel',{}),('DELETE',entry,{}),('GET',entry,{})]:
            self.assertEqual(call(method,path,409,token=tokens[0],expected_actor=str(users[1]),**kwargs)['code'],'import_actor_mismatch')
            self.assertEqual(call(method,path,409,token=tokens[1],expected_actor=str(users[0]),**kwargs)['code'],'import_actor_mismatch')
        self.assertEqual(snapshot(),baseline)
        self.assertEqual(call('POST',entry+'/cancel',200),{'uid':uid,'status':'draft_exists','publication_id':uid})
        with engine.begin() as conn:conn.execute(text("UPDATE editor_article_imports SET expires_at=now()-interval '1 second' WHERE id=:id"),{'id':UUID(uid)})
        call('GET',entry,404)
        self.assertEqual(call('POST',entry+'/cancel',200),{'uid':uid,'status':'draft_exists','publication_id':uid})
        self.assertIsNone(call('GET',route+'/current',200))
        for count,suffix in [(11,'two'),(46,'three')]:
            p,files=packet(count,suffix);entry=route+'/'+p['uid'];call('POST',route,201,p)
            before=count_media()
            for key,raw in files.items():call('PUT',entry+'/images/'+key,200,raw=raw,mime='image/png')
            self.assertEqual(count_media(),before);finish(p,files)
        self.assertEqual(count_media(),70);self.assertEqual(len(set(assets)),70)
        p,files=packet(1,'discard');entry=route+'/'+p['uid'];call('POST',route,201,p)
        call('PUT',entry+'/images/i1',200,raw=files['i1'],mime='image/png')
        call('DELETE',entry,204);call('GET',entry,404);self.assertEqual(call('POST',route,409,p)['code'],'import_cancelled');self.assertIsNone(call('GET',route+'/current',200));self.assertEqual(count_media(),70)
        # Expiry releases reserved bytes and cannot create or publish a draft.
        p,files=packet(1,'expiry');entry=route+'/'+p['uid'];call('POST',route,201,p)
        call('PUT',entry+'/images/i1',200,raw=files['i1'],mime='image/png')
        with engine.begin() as conn:
            conn.execute(text("UPDATE editor_article_imports SET expires_at=now()-interval '1 second' WHERE id=:id"),{'id':UUID(p['uid'])})
        self.assertIsNone(call('GET',route+'/current',200));call('GET',entry,404);call('GET',public+p['slug'],404);self.assertEqual(count_media(),70)
        with engine.connect() as conn:
            self.assertEqual(conn.scalar(text('SELECT count(*) FROM editor_article_import_images WHERE image_bytes IS NOT NULL AND import_id IN (SELECT id FROM editor_article_imports WHERE owner_uid=:id)'),{'id':users[0]}),0)
            self.assertEqual(conn.scalar(text('SELECT count(*) FROM publications WHERE slug LIKE :p AND draft_version=1 AND NOT is_published'),{'p':prefix+'-%'}),3)

        # Cancellation is authoritative even when the first POST is delayed.
        p,files=packet(1,'cancel-before');entry=route+'/'+p['uid']
        call('POST',entry+'/cancel',401,token=None);call('POST',entry+'/cancel',403,token=tokens[2])
        call('POST',entry+'/cancel',403,request_origin='https://evil.example.test')
        cancelled={'uid':p['uid'],'status':'cancelled'}
        self.assertEqual(call('POST',entry+'/cancel',200),cancelled)
        self.assertEqual(call('POST',route,409,p)['code'],'import_cancelled')
        self.assertEqual(call('POST',entry+'/cancel',200),cancelled)
        self.assertIsNone(call('GET',route+'/current',200))
        # Actual HTTPS first request is already in flight but its JSON body is
        # incomplete. Explicit cancellation wins before the rest arrives.
        p,files=packet(1,'delayed-begin');entry=route+'/'+p['uid'];body=json.dumps(p).encode()
        endpoint=urlsplit(origin)
        partial=http.client.HTTPSConnection(endpoint.hostname,endpoint.port,timeout=10,
                    context=ssl.create_default_context(cafile=os.environ['LOGOS_EDITOR_TEST_CERT']))
        try:
            partial.putrequest('POST',route)
            for k,v in {'Origin':origin,'Cookie':'__Secure-logos-editor='+tokens[0],'X-Logos-Import-Actor':str(users[0]),
                        'Content-Type':'application/json','Content-Length':str(len(body))}.items():partial.putheader(k,v)
            partial.endheaders();partial.send(body[:len(body)//2])
            self.assertEqual(call('POST',entry+'/cancel',200),{'uid':p['uid'],'status':'cancelled'})
            partial.send(body[len(body)//2:])
            with partial.getresponse() as resp:
                self.assertEqual(resp.status,409);self.assertEqual(json.loads(resp.read())['code'],'import_cancelled')
        finally:partial.close()
        self.assertIsNone(call('GET',route+'/current',200));call('GET',public+p['slug'],404)
        p,files=packet(1,'cancel-race');entry=route+'/'+p['uid']
        with ThreadPoolExecutor(2) as pool:
            begin=pool.submit(call,'POST',route,(201,409),p)
            cancel=pool.submit(call,'POST',entry+'/cancel',200)
            begin.result();self.assertEqual(cancel.result(),{'uid':p['uid'],'status':'cancelled'})
        self.assertIsNone(call('GET',route+'/current',200))
        self.assertEqual(call('POST',route,409,p)['code'],'import_cancelled')
        call('GET',public+p['slug'],404)
        # Concurrent complete/cancel has exactly one terminal interpretation.
        p,files=packet(1,'complete-cancel-race');entry=route+'/'+p['uid'];call('POST',route,201,p)
        call('PUT',entry+'/images/i1',200,raw=files['i1'],mime='image/png')
        with ThreadPoolExecutor(2) as pool:
            completed=pool.submit(call,'POST',entry+'/complete',(200,404))
            cancelled=pool.submit(call,'POST',entry+'/cancel',200)
            completion=completed.result();terminal=cancelled.result()
        if terminal['status']=='draft_exists':
            self.assertEqual(completion['status'],'completed')
            aid=completion['images'][0]['asset_id']
            self.assertEqual(call('GET',base+'/drafts/'+p['uid'],200)['version'],1)
            with engine.begin() as conn:
                conn.execute(text('DELETE FROM publications WHERE id=:id'),{'id':UUID(p['uid'])})
                conn.execute(text('DELETE FROM media_assets WHERE id=:id'),{'id':UUID(aid)})
        else:
            self.assertEqual(terminal['status'],'cancelled');self.assertEqual(completion['code'],'import_not_found')
            self.assertEqual(call('POST',route,409,p)['code'],'import_cancelled')
        call('GET',public+p['slug'],404);self.assertEqual(count_media(),70)
        # Reserve a cancellation slot for live imports even when explicit
        # absent-UID cancellation reaches the owner's bound.
        p,files=packet(1,'cancel-capacity');entry=route+'/'+p['uid'];call('POST',route,201,p)
        added=[]
        with engine.begin() as conn:
            own=conn.scalar(text('SELECT count(*) FROM editor_article_import_cancellations WHERE owner_uid=:owner'),{'owner':users[0]})
            for _ in range(127-own):
                tid=uuid4();added.append(tid)
                conn.execute(text("INSERT INTO editor_article_import_cancellations(owner_uid,import_id,expires_at) VALUES(:owner,:id,now()+interval '24 hours')"),{'owner':users[0],'id':tid})
        self.assertEqual(call('POST',route+'/'+str(uuid4())+'/cancel',409)['code'],'import_conflict')
        self.assertEqual(call('POST',entry+'/cancel',200)['status'],'cancelled')
        self.assertEqual(call('POST',route,409,p)['code'],'import_cancelled')
        self.assertIsNone(call('GET',route+'/current',200))
        with engine.begin() as conn:
            conn.execute(text('DELETE FROM editor_article_import_cancellations WHERE owner_uid=:owner AND import_id=ANY(:ids)'),{'owner':users[0],'ids':added})
        # Cancellation must not edit a user-owned published article either.
        control_uid=str(uuid4());control_slug=prefix+'-explicit-published-control'
        control=call('POST',base+'/drafts',201,{'uid':control_uid,'slug':control_slug,'title':'Контроль','content':'<p>Синтетический контроль</p>','category_id':category})
        call('POST',base+'/drafts/'+control_uid+'/publish',200,{'expected_version':control['version'],'expected_state_version':control['state_version'],'include_images':False})
        before=call('GET',public+control_slug,200)
        self.assertEqual(call('POST',route+'/'+control_uid+'/cancel',200),{'uid':control_uid,'status':'draft_exists','publication_id':control_uid})
        self.assertEqual(call('GET',public+control_slug,200),before)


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
