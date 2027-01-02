"""Synthetic actual HTTPS/PostgreSQL scoped integration (no real Sites or data)."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timedelta,timezone
from hashlib import sha256
import http.client, json, os, ssl, time, subprocess, tempfile
from pathlib import Path
from unittest import TestCase
from urllib.error import HTTPError
from urllib.request import build_opener, HTTPSHandler, ProxyHandler, Request
from urllib.parse import urlsplit
from uuid import UUID,uuid4
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy.exc import DBAPIError
from sqlalchemy import create_engine,text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from components.auth.editor_sessions import issue_after_verified_login

BASE='/api/integrations/logos/v1'
MANAGE='/api/editor/integrations/sites-grants'


class ExternalEditor(TestCase):
    def test_scoped_https_draft_api(self):
        target=make_url(os.environ['LOGOS_EDITOR_TEST_DSN']);origin=os.environ['LOGOS_EDITOR_TEST_HTTPS']
        self.assertEqual(target.host,'127.0.0.1');self.assertTrue(target.database.endswith('_test'))
        self.assertEqual((urlsplit(origin).scheme,urlsplit(origin).hostname),('https','127.0.0.1'))
        engine=create_engine(target);self.addCleanup(engine.dispose)
        owners=[uuid4() for _ in range(3)];prefix='ai09-'+uuid4().hex[:12];category=None;source=str(uuid4())
        with Session(engine) as db,db.begin():
            tokens=[]
            for uid,role in zip(owners,['admin','admin','editor']):
                db.execute(text("""INSERT INTO users(uid,phone,email,password,firstname,surname,patronymic,
                  monc,holy_orders,role,user_image,status,register_date,is_deleted)
                  VALUES(:id,:phone,:email,'fixture-only','Тест','','',false,false,999,'fixture','offline',now(),false)"""),
                  {'id':uid,'phone':str(uid),'email':f'{uid}@example.test'})
                db.execute(text('INSERT INTO editor_grants(user_uid,editor_role) VALUES(:uid,:role)'),{'uid':uid,'role':role})
                tokens.append(issue_after_verified_login(db,uid))
        def cleanup():
            with engine.begin() as conn:
                conn.execute(text('DELETE FROM editor_external_grants WHERE owner_uid=ANY(:ids)'),{'ids':owners})
                conn.execute(text('DELETE FROM publications WHERE slug LIKE :prefix'),{'prefix':prefix+'-%'})
                if category:conn.execute(text('DELETE FROM categories WHERE id=:id'),{'id':UUID(category)})
                conn.execute(text('DELETE FROM research_source_revisions WHERE source_id=:id'),{'id':UUID(source)})
                conn.execute(text('DELETE FROM research_source_details WHERE source_id=:id'),{'id':UUID(source)})
                conn.execute(text('DELETE FROM editorial_sources WHERE id=:id'),{'id':UUID(source)})
                conn.execute(text('DELETE FROM users WHERE uid=ANY(:ids)'),{'ids':owners})
        self.addCleanup(cleanup)
        opener=build_opener(ProxyHandler({}),HTTPSHandler(context=ssl.create_default_context(cafile=os.environ['LOGOS_EDITOR_TEST_CERT'])))
        def call(method,path,expected,body=None,headers=None,raw=None):
            h=dict(headers or {})
            if body is not None:raw=json.dumps(body,ensure_ascii=False).encode();h['Content-Type']='application/json'
            if raw is not None:h.setdefault('Content-Type','application/json')
            try:r=opener.open(Request(origin+path,method=method,data=raw,headers=h),timeout=15)
            except HTTPError as exc:r=exc
            with r:
                value=r.read();self.assertIn(r.status,expected if isinstance(expected,tuple) else (expected,),(method,path,r.status,value[:160]))
                if path.startswith((BASE,MANAGE)) and r.status not in (404,405):self.assertIn('no-store',r.headers.get('Cache-Control',''))
                return json.loads(value) if r.headers.get('Content-Type','').startswith('application/json') else value
        def browser(i=0,actor=None):
            return {'Origin':origin,'Cookie':'__Secure-logos-editor='+tokens[i],'X-Logos-Grant-Actor':str(owners[i] if actor is None else actor)}
        def bearer(token):return {'Authorization':'Bearer '+token}
        def issue_packet(mode='drafts',i=0):
            clock=call('GET',MANAGE,200,headers=browser(i))['server_time']
            expiry=(datetime.fromisoformat(clock.replace('Z','+00:00'))+timedelta(hours=1)).isoformat(timespec='milliseconds').replace('+00:00','Z')
            return {'request_id':str(uuid4()),'mode':mode,'hours':1,'expires_at':expiry,'confirm':True}
        def grant(mode='drafts',i=0,packet=None,concurrent=False):
            packet=packet or issue_packet(mode,i)
            if concurrent:
                with ThreadPoolExecutor(2) as pool:
                    jobs=[pool.submit(call,'POST',MANAGE,(200,201),packet,browser(i)) for _ in range(2)]
                    outcomes=[j.result() for j in jobs]
                first,repeat=next(x for x in outcomes if x.get('receipt')=='created'),next(x for x in outcomes if x.get('receipt')=='existing')
                self.assertEqual(first['id'],repeat['id']);self.assertNotIn('token',repeat);self.assertEqual(repeat['request_id'],packet['request_id']);value=first
            else:value=call('POST',MANAGE,201,packet,browser(i))
            self.assertRegex(value['token'],r'^logos_ai_[0-9a-f]{64}$');self.assertEqual(value['mode'],mode);self.assertEqual(value['request_id'],packet['request_id']);self.assertEqual(value['receipt'],'created');return value,packet
        category=call('POST','/api/editor/categories',201,{'slug':prefix+'-rubric','title':'Стенд AI09','parent_id':None},browser())['id']
        self.assertEqual(call('GET',BASE+'/site-info',401)['code'],'authorization_required')
        self.assertEqual(call('GET',BASE+'/site-info',403,headers=browser())['code'],'transport_denied')
        self.assertEqual(call('GET',MANAGE,422,headers={'Origin':origin,'Cookie':'__Secure-logos-editor='+tokens[0]})['code'],'actor_required')
        call('POST',MANAGE,403,{'mode':'drafts','hours':1,'confirm':True},browser(2))
        call('POST',MANAGE,401,{'mode':'drafts','hours':1,'confirm':True},browser(1,owners[0]))
        call('POST',MANAGE,422,{'mode':'drafts','hours':1,'confirm':False},browser())
        call('POST',MANAGE,422,{'mode':'publish','hours':1,'confirm':True},browser())
        read,read_packet=grant('read');write,write_packet=grant(concurrent=True);other,other_packet=grant(i=1,packet=write_packet)
        self.assertNotEqual(write['id'],other['id']);self.assertNotEqual(write['token'],other['token'])
        # M06's separate private source ACL coexists with an active AI09 grant.
        marker=prefix+'-private-source';research_headers={**browser(),'X-Logos-Research-Actor':str(owners[0])}
        fields={'uid':source,'description':marker,'url':'https://example.test/private','archive_reference':marker,'work_title':'Fixture','edition':'First','kind':'game','provenance':marker,'rights':'private','access_note':marker}
        saved_source=call('POST','/api/editor/research-sources',201,fields,research_headers);self.assertEqual(saved_source['scope'],'research_private')
        call('GET',BASE+'/research-sources/'+source,404,headers=bearer(write['token']))
        call('GET','/api/editor/research-sources/'+source,(401,403),headers=bearer(write['token']))
        self.assertEqual(call('GET','/api/editor/research-sources/'+source,200,headers=research_headers),saved_source)
        repeat=call('POST',MANAGE,200,write_packet,browser());self.assertEqual(repeat['id'],write['id']);self.assertNotIn('token',repeat)
        call('POST',MANAGE,409,{**write_packet,'mode':'read'},browser())
        expired={**write_packet,'request_id':str(uuid4()),'expires_at':'2020-01-01T00:00:00.000Z'};call('POST',MANAGE,422,expired,browser())
        with engine.connect() as c:self.assertEqual(c.scalar(text('SELECT count(*) FROM editor_external_grants WHERE owner_uid=:owner AND request_id=:request'),{'owner':owners[0],'request':UUID(write_packet['request_id'])}),1)
        self.assertNotIn('token',str(call('GET',MANAGE,200,headers=browser())))
        self.assertEqual(len(call('GET',MANAGE,200,headers=browser(1))['items']),1)
        call('POST',MANAGE+'/'+write['id']+'/revoke',404,{'confirm':True},browser(1))
        # Browser cookies and bearer never substitute for each other.
        call('GET',MANAGE,401,headers={'Origin':origin,'X-Logos-Grant-Actor':str(owners[0]),**bearer(write['token'])})
        call('GET',BASE+'/site-info',403,headers={**bearer(write['token']),'Origin':origin})
        call('GET',BASE+'/site-info?token=x',403,headers=bearer(write['token']))
        endpoint=urlsplit(origin);connection=http.client.HTTPSConnection(endpoint.hostname,endpoint.port,timeout=10,context=ssl.create_default_context(cafile=os.environ['LOGOS_EDITOR_TEST_CERT']))
        try:
            connection.putrequest('GET',BASE+'/site-info');connection.putheader('Authorization','Bearer '+write['token']);connection.putheader('Authorization','Bearer '+other['token']);connection.endheaders()
            with connection.getresponse() as r:self.assertEqual(r.status,401);r.read()
        finally:connection.close()
        self.assertEqual(call('GET',BASE+'/site-info',200,headers=bearer(read['token']))['actions'],['get_site_info','list_categories','get_draft'])
        cat=call('GET',BASE+'/categories',200,headers=bearer(read['token']))['items'];self.assertIn(category,[c['id'] for c in cat]);self.assertEqual(set(cat[0]),{'id','title','slug','parent_id','is_visible'})
        uid=str(uuid4());packet={'uid':uid,'slug':prefix+'-first','title':'Статья','category_id':category,'content':'<h2 id="intro">Глава</h2><p>Текст <a href="https://example.test/source" data-logos-citation="true">Источник</a></p>'}
        call('POST',BASE+'/drafts',403,packet,bearer(read['token']))
        call('POST',BASE+'/drafts',422,{**packet,'owner_uid':str(owners[1])},bearer(write['token']))
        call('POST',BASE+'/drafts',422,{**packet,'content':'<script>bad</script>'},bearer(write['token']))
        call('POST',BASE+'/drafts',409,{**packet,'content':'<img src="/api/editor/import-media/i" alt="">'},bearer(write['token']))
        call('POST',BASE+'/drafts',413,raw=b' '* (768*1024+1),headers=bearer(write['token']))
        call('POST',BASE+'/drafts',422,raw=b'{"uid":"a","uid":"b"}',headers=bearer(write['token']))
        # Same exact create identity produces exactly one initial revision.
        with ThreadPoolExecutor(2) as pool:
            created=[pool.submit(call,'POST',BASE+'/drafts',(200,201),packet,bearer(write['token'])) for _ in range(2)]
            first,repeat=(job.result() for job in created)
        self.assertEqual(first,repeat);self.assertEqual(first['version'],1);self.assertEqual(first['status'],'draft')
        call('POST',BASE+'/drafts',409,{**packet,'title':'changed'},bearer(write['token']))
        self.assertEqual(call('GET',BASE+'/drafts/'+uid,200,headers=bearer(read['token'])),first)
        call('GET',BASE+'/drafts/'+uid,404,headers=bearer(other['token']))
        call('GET',BASE+'/drafts/5b82b7bf-0463-4f27-9c38-31cffc8dfcc0',404,headers=bearer(write['token']))
        update={'request_id':str(uuid4()),'expected_version':1,'expected_state_version':0,'title':'Новая редакция','content':'<p>Исправлено</p>','category_id':category}
        call('PUT',BASE+'/drafts/'+uid,404,update,bearer(other['token']))
        call('PUT',BASE+'/drafts/'+uid,403,update,bearer(read['token']))
        with ThreadPoolExecutor(2) as pool:
            updated=[pool.submit(call,'PUT',BASE+'/drafts/'+uid,200,update,bearer(write['token'])) for _ in range(2)]
            second,repeat=(job.result() for job in updated)
        self.assertEqual(second,repeat);self.assertEqual(second['version'],2)
        call('PUT',BASE+'/drafts/'+uid,409,{**update,'content':'<p>other</p>'},bearer(write['token']))
        call('PUT',BASE+'/drafts/'+uid,409,{**update,'request_id':str(uuid4())},bearer(write['token']))
        # Native editor changes still enforce the same version; old replay cannot overwrite.
        native=call('PUT','/api/editor/drafts/'+uid,200,{'title':'Ручное изменение','content':'<p>Ручной текст</p>','expected_version':2},browser());self.assertEqual(native['version'],3)
        call('PUT',BASE+'/drafts/'+uid,409,update,bearer(write['token']))
        call('POST',BASE+'/drafts/'+uid+'/publish',404,{},bearer(write['token']))
        call('POST',BASE+'/drafts/'+uid+'/restore',404,{},bearer(write['token']))
        call('DELETE',BASE+'/drafts/'+uid,405,headers=bearer(write['token']))
        call('GET','/api/public/v1/sites/logos/publications/'+packet['slug'],404)
        native_id=str(uuid4());native_packet={**packet,'uid':native_id,'slug':prefix+'-native-published'}
        call('POST','/api/editor/drafts',201,native_packet,browser());call('POST','/api/editor/drafts/'+native_id+'/publish',200,{'expected_version':1},browser())
        call('GET',BASE+'/drafts/'+native_id,404,headers=bearer(write['token']));call('PUT',BASE+'/drafts/'+native_id,404,{**update,'request_id':str(uuid4())},bearer(write['token']))
        # Expiration while waiting on actual row lock rolls back revision + audit.
        delayed,_=grant(i=1);foreign_id=str(uuid4());foreign_packet={**packet,'uid':foreign_id,'slug':prefix+'-second'}
        call('POST',BASE+'/drafts',201,foreign_packet,bearer(delayed['token']))
        delayed_update={**update,'request_id':str(uuid4())}
        with engine.begin() as c:c.execute(text("UPDATE editor_external_grants SET expires_at=clock_timestamp()+interval '1.8 seconds' WHERE id=:id"),{'id':UUID(delayed['id'])})
        barrier=engine.connect();tx=barrier.begin()
        barrier.execute(text('SELECT id FROM publications WHERE id=:id FOR UPDATE'),{'id':UUID(foreign_id)})
        with ThreadPoolExecutor(1) as pool:
            task=pool.submit(call,'PUT',BASE+'/drafts/'+foreign_id,401,delayed_update,bearer(delayed['token']))
            deadline=time.monotonic()+1.0;observed=False
            while time.monotonic()<deadline:
                with engine.connect() as c:
                    observed=c.scalar(text("SELECT EXISTS(SELECT 1 FROM pg_stat_activity WHERE wait_event_type='Lock' AND query LIKE '%SELECT owner_uid FROM publications%')"))
                if observed:break
                time.sleep(.025)
            self.assertTrue(observed,'Actual publication row lock wait must be observed')
            time.sleep(1.9);tx.commit();barrier.close();task.result(timeout=12)
        with engine.begin() as c:
            self.assertEqual(c.scalar(text('SELECT draft_version FROM publications WHERE id=:id'),{'id':UUID(foreign_id)}),1)
            self.assertEqual(c.scalar(text('SELECT count(*) FROM editor_external_audit WHERE grant_id=:id AND action=\'draft_update\''),{'id':UUID(delayed['id'])}),0)
        # Role downgrade, explicit owner-only revocation and expiry fail closed.
        with engine.begin() as c:c.execute(text("UPDATE editor_grants SET editor_role='editor' WHERE user_uid=:uid"),{'uid':owners[0]})
        call('GET',BASE+'/site-info',401,headers=bearer(write['token']))
        with engine.begin() as c:c.execute(text("UPDATE editor_grants SET editor_role='admin' WHERE user_uid=:uid"),{'uid':owners[0]})
        self.assertTrue(call('POST',MANAGE+'/'+write['id']+'/revoke',200,{'confirm':True},browser())['revoked'])
        call('GET',BASE+'/drafts/'+uid,401,headers=bearer(write['token']))
        replay_revoked=call('POST',MANAGE,200,write_packet,browser());self.assertTrue(replay_revoked['revoked']);self.assertNotIn('token',replay_revoked)
        # Token stored only as digest, audit contains metadata with exact CAS receipt.
        with engine.begin() as c:
            row=c.execute(text('SELECT token_digest,calls FROM editor_external_grants WHERE id=:id'),{'id':UUID(write['id'])}).one()
            self.assertEqual(row.token_digest,sha256(write['token'].encode()).hexdigest())
            audits=c.execute(text('SELECT action,request_id,version FROM editor_external_audit WHERE grant_id=:id ORDER BY id'),{'id':UUID(write['id'])}).all()
            self.assertEqual([x.action for x in audits].count('grant_issue'),1);self.assertEqual([x.action for x in audits].count('grant_issue_replay'),1);self.assertEqual([x.action for x in audits].count('draft_create'),1);self.assertEqual([x.action for x in audits].count('draft_update'),1);self.assertEqual([x.action for x in audits].count('draft_update_replay'),1)
            self.assertEqual(c.scalar(text('SELECT count(*) FROM publication_draft_revisions WHERE publication_id=:id'),{'id':UUID(uid)}),3)
            self.assertEqual(c.scalar(text('SELECT count(*) FROM publications WHERE slug=\'stable-fixture\' AND is_published')),1)
        # Both modules must restore from one full synthetic PostgreSQL backup;
        # the previous M06 suite additionally verifies private attachment bytes.
        cfg=Config('alembic.ini');script=ScriptDirectory.from_config(cfg);head=script.get_current_head()
        self.assertIn('logos_ai09_external_grants',[r.revision for r in script.iterate_revisions(head,'base')])
        self.assertEqual(call('GET','/api/editor/research-sources/'+source,200,headers=research_headers),saved_source)
        with engine.connect() as c:
            self.assertEqual(c.scalar(text('SELECT version_num FROM alembic_version')),head)
            grant_row=c.execute(text('SELECT token_digest,request_id,mode,revoked_at,calls FROM editor_external_grants WHERE id=:id'),{'id':UUID(write['id'])}).one()
            source_row=c.scalar(text('SELECT snapshot FROM research_source_revisions WHERE source_id=:id AND version=1'),{'id':UUID(source)})
            draft_rows=c.execute(text('SELECT version,title,content FROM publication_draft_revisions WHERE publication_id=:id ORDER BY version'),{'id':UUID(uid)}).all()
        if os.environ.get('LOGOS_TEST_BACKUP_RESTORE')=='1':
            restored='logos_ai09_'+uuid4().hex+'_test';admin=create_engine(target.set(database='postgres'),isolation_level='AUTOCOMMIT')
            env={**os.environ,'PGPASSWORD':target.password or ''};args=['-h',target.host,'-p',str(target.port),'-U',target.username]
            with tempfile.TemporaryDirectory(prefix='logos-ai09-recovery-') as tmp:
                dump=str(Path(tmp)/'fixture.dump');subprocess.run(['pg_dump',*args,'-Fc','-f',dump,target.database],env=env,check=True,timeout=60)
                with admin.connect() as c:c.exec_driver_sql('CREATE DATABASE '+restored)
                try:
                    subprocess.run(['pg_restore',*args,'--no-owner','--no-acl','--exit-on-error','-d',restored,dump],env=env,check=True,timeout=60)
                    clone=create_engine(target.set(database=restored))
                    try:
                        with clone.connect() as c:
                            self.assertEqual(c.scalar(text('SELECT version_num FROM alembic_version')),head)
                            self.assertEqual(c.execute(text('SELECT token_digest,request_id,mode,revoked_at,calls FROM editor_external_grants WHERE id=:id'),{'id':UUID(write['id'])}).one(),grant_row)
                            self.assertEqual(c.scalar(text('SELECT snapshot FROM research_source_revisions WHERE source_id=:id AND version=1'),{'id':UUID(source)}),source_row)
                            self.assertEqual(c.execute(text('SELECT version,title,content FROM publication_draft_revisions WHERE publication_id=:id ORDER BY version'),{'id':UUID(uid)}).all(),draft_rows)
                            self.assertEqual(c.scalar(text('SELECT count(*) FROM publications WHERE slug=\'stable-fixture\' AND is_published')),1)
                    finally:clone.dispose()
                finally:
                    with admin.connect() as c:c.exec_driver_sql('DROP DATABASE '+restored+' WITH (FORCE)')
                    admin.dispose()
            print('AI09+M06 full pg_dump/pg_restore: exact grant metadata, research-source revision, draft revisions and public control verified')
        # Active grants prevent downgrade of this migration, whatever its
        # agreed final linear parent is. No schema loss while delegation exists.
        parent=script.get_revision('logos_ai09_external_grants').down_revision
        with self.assertRaises(DBAPIError):command.downgrade(cfg,parent)
        with engine.connect() as c:self.assertEqual(c.scalar(text('SELECT version_num FROM alembic_version')),head)
        # Bounded attempt budget includes invalid operations; independent read grant.
        for _ in range(35):
            try:result=call('GET',BASE+'/site-info',(200,429),headers=bearer(read['token']))
            except AssertionError:raise
            if result.get('code')=='rate_limit':break
        else:self.fail('Expected rate limit')
