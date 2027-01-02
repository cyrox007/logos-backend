"""Private notes over real synthetic PostgreSQL and HTTPS."""
import json
import os
import ssl
from urllib.error import HTTPError
from urllib.parse import urlsplit,urlencode
from urllib.request import build_opener,HTTPSHandler,ProxyHandler,Request
from unittest import TestCase
from uuid import uuid4
from concurrent.futures import ThreadPoolExecutor
from sqlalchemy import create_engine,text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from sqlalchemy.exc import DBAPIError
from alembic import command
from alembic.config import Config
from components.auth.editor_sessions import issue_after_verified_login,revoke_editor_session


class NotesRegistry(TestCase):
    def test_capture_privacy_revisions_autosave_contract(self):
        target=make_url(os.environ['LOGOS_EDITOR_TEST_DSN']);origin=os.environ['LOGOS_EDITOR_TEST_HTTPS']
        self.assertEqual(target.host,'127.0.0.1');self.assertTrue(target.database.endswith('_test'));self.assertEqual((urlsplit(origin).scheme,urlsplit(origin).hostname),('https','127.0.0.1'))
        engine=create_engine(target);self.addCleanup(engine.dispose);owners=[uuid4() for _ in range(3)];tokens=[]
        with Session(engine) as db,db.begin():
            for uid,role in zip(owners,['author','admin','corrector']):
                db.execute(text("""INSERT INTO users(uid,phone,email,password,firstname,surname,patronymic,monc,holy_orders,role,user_image,status,register_date,is_deleted) VALUES(:id,:phone,:email,'fixture-only','Тест','','',false,false,999,'fixture','offline',now(),false)"""),{'id':uid,'phone':str(uid),'email':f'{uid}@example.test'})
                db.execute(text('INSERT INTO editor_grants(user_uid,editor_role) VALUES(:uid,:role)'),{'uid':uid,'role':role});tokens.append(issue_after_verified_login(db,uid))
        def cleanup_rows():
            with engine.begin() as conn:
                conn.execute(text('DELETE FROM author_note_revisions WHERE note_id IN (SELECT id FROM author_notes WHERE owner_uid=ANY(:ids))'),{'ids':owners})
                conn.execute(text('DELETE FROM author_notes WHERE owner_uid=ANY(:ids)'),{'ids':owners})
        def cleanup():
            cleanup_rows()
            with engine.begin() as conn:conn.execute(text('DELETE FROM users WHERE uid=ANY(:ids)'),{'ids':owners})
        self.addCleanup(cleanup)
        base='/api/editor/notes';public='/api/public/v1/sites/logos'
        def call(method,path,status,body=None,account=0,actor='default',origin_header=origin):
            h={'Origin':origin_header}
            if account is not None:
                h['Cookie']='__Secure-logos-editor='+tokens[account]
                if actor=='default':actor=str(owners[account])
            if actor not in ('default',None):h['X-Logos-Research-Actor']=actor
            raw=None
            if body is not None:raw=json.dumps(body,ensure_ascii=False).encode();h['Content-Type']='application/json'
            opener=build_opener(ProxyHandler({}),HTTPSHandler(context=ssl.create_default_context(cafile=os.environ['LOGOS_EDITOR_TEST_CERT'])))
            try:r=opener.open(Request(origin+path,method=method,data=raw,headers=h),timeout=15)
            except HTTPError as exc:r=exc
            with r:
                raw=r.read();self.assertIn(r.status,(status,) if isinstance(status,int) else status,(method,path,r.status,raw[:200]))
                if path.startswith(base):self.assertEqual(r.headers.get('Cache-Control'),'no-store')
                return json.loads(raw) if r.headers.get('Content-Type','').startswith('application/json') else raw
        marker='закрытаязаметка'+uuid4().hex;fields={'title':'','content':marker+'\n<script>только текст</script>','content_format':'text','provenance_kind':'dictation','provenance_detail':'Исходный голос автора','observed_at':'2027-01-01T10:00:00+03:00'}
        p={**fields,'uid':str(uuid4())};entry=base+'/'+p['uid']
        def snap():
            with engine.connect() as conn:
                return tuple(conn.execute(text(sql),{'ids':owners}).scalars().all() for sql in ('SELECT to_jsonb(t)::text FROM author_notes t WHERE owner_uid=ANY(:ids) ORDER BY id','SELECT to_jsonb(t)::text FROM author_note_revisions t WHERE actor_uid=ANY(:ids) ORDER BY note_id,version'))
        baseline=snap();call('POST',base,401,p,account=None);call('POST',base,422,p,actor=None);call('POST',base,403,p,account=2);call('POST',base,403,p,origin_header='https://invalid.example')
        self.assertEqual(call('POST',base,409,p,account=1,actor=str(owners[0]))['code'],'research_actor_mismatch')
        for bad in ({**p,'content':''},{**p,'content':'я'*65537},{**p,'observed_at':'2027-01-01T10:00'},{**p,'provenance_kind':'verified'},
                    *({**p,'content_format':'html','content':html} for html in ('<script>alert(1)</script>','<img src="https://example.test/x">',f'<img data-logos-editor-image="{uuid4()}" alt="x">','<img src="/api/editor/import-media/i1" alt="x">','<a href="javascript:alert(1)">x</a>','<a href="https://example.test/">x</a>'))):
            call('POST',base,422,bad)
        call('POST',base,413,{**p,'content':'x'*310000})
        self.assertEqual(snap(),baseline)
        first=call('POST',base,201,p);self.assertEqual((first['title'],first['content'],first['observed_at'],first['version']),('',fields['content'],'2027-01-01T07:00:00+00:00',1))
        saved=snap();self.assertEqual(call('POST',base,200,p),first);call('POST',base,409,{**p,'content':'changed'});self.assertEqual(snap(),saved)
        self.assertEqual(call('GET',base,200,account=1)['items'],[])
        for path in (entry,entry+'/history',entry+'/history/1'):
            call('GET',path,404,account=1);call('GET',path,409,account=1,actor=str(owners[0]))
        update={'operation':'revise','expected_version':1,'fields':{**fields,'title':'Уточнение','content':'Ручная расшифровка','provenance_kind':'author'}}
        call('PUT',entry,404,update,account=1);call('PUT',entry,409,update,account=1,actor=str(owners[0]));self.assertEqual(snap(),saved)
        call('PUT',entry,422,{**update,'fields':{**update['fields'],'content_format':'html','content':'<p>change</p>'}})
        def compete(value):return call('PUT',entry,(200,409),{**update,'fields':{**update['fields'],'content':value}})
        with ThreadPoolExecutor(2) as pool:out=list(pool.map(compete,['Ручная A','Ручная B']))
        self.assertEqual(sum(r.get('version')==2 for r in out),1)
        current=call('GET',entry,200);self.assertEqual(current['version'],2);self.assertEqual(call('GET',entry+'/history/1',200),first)
        same={'operation':'revise','expected_version':2,'fields':{k:current[k] for k in fields}}
        self.assertEqual(call('PUT',entry,200,same),current);self.assertEqual([x['version'] for x in call('GET',entry+'/history',200)['items']],[2,1])
        archived=call('PUT',entry,200,{'operation':'archive','expected_version':2});self.assertEqual(archived['status'],'archived')
        trashed=call('PUT',entry,200,{'operation':'trash','expected_version':3});self.assertEqual(trashed['previous_status'],'archived')
        call('PUT',entry,409,{**same,'expected_version':4});restored=call('PUT',entry,200,{'operation':'restore','expected_version':4});self.assertEqual((restored['status'],restored['previous_status']),('archived','active'));self.assertEqual(call('PUT',entry,200,{'operation':'restore','expected_version':5})['status'],'active')
        html='<p>Точный <strong>текст</strong> <a href="https://example.test/source" data-logos-citation="true">Источник</a></p>'
        htmlrow=call('POST',base,201,{**p,'uid':str(uuid4()),'content_format':'html','content':html,'observed_at':None});self.assertEqual(htmlrow['content'],html)
        for _ in range(30):call('POST',base,201,{**p,'uid':str(uuid4())})
        page=call('GET',base,200);self.assertEqual(len(page['items']),30);self.assertTrue(page['before']);tail=call('GET',base+'?'+urlencode({'before':page['before']}),200);self.assertEqual(len(tail['items']),2);self.assertFalse(tail['before']);self.assertFalse(set(x['id'] for x in page['items'])&set(x['id'] for x in tail['items']));self.assertNotIn('content',page['items'][0])
        for path in (public+'/publications',public+'/publications?'+urlencode({'q':marker}),public+'/bootstrap',public+'/collections',public+'/sources',public+'/notes',public+'/notes/'+p['uid']):
            response=call('GET',path,(200,404),account=None);self.assertNotIn(marker,json.dumps(response,ensure_ascii=False))
        with Session(engine) as db,db.begin():revoke_editor_session(db,tokens[0])
        call('GET',entry,401);call('PUT',entry,401,{'operation':'archive','expected_version':6})
        cfg=Config('alembic.ini')
        with self.assertRaises(DBAPIError):command.downgrade(cfg,'logos_0023_research_registry')
        call('GET',entry,404,account=1);cleanup_rows()
        try:command.downgrade(cfg,'logos_0023_research_registry')
        finally:command.upgrade(cfg,'head')
        self.assertEqual(call('GET',base,200,account=1)['items'],[])
