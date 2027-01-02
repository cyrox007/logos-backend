"""M02 actual HTTPS and PostgreSQL; never use a real database or editor."""
import json
import os
import ssl
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError
from urllib.parse import urlsplit, urlencode
from urllib.request import build_opener, HTTPSHandler, ProxyHandler, Request
from unittest import TestCase
from uuid import uuid4
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from sqlalchemy.exc import DBAPIError
from alembic import command
from alembic.config import Config
from components.auth.editor_sessions import issue_after_verified_login, revoke_editor_session


class ResearchRegistry(TestCase):
    def test_owner_scoped_revision_registry(self):
        target=make_url(os.environ['LOGOS_EDITOR_TEST_DSN'])
        origin=os.environ['LOGOS_EDITOR_TEST_HTTPS']
        self.assertEqual(target.host,'127.0.0.1')
        self.assertTrue(target.database.endswith('_test'))
        self.assertEqual((urlsplit(origin).scheme,urlsplit(origin).hostname),('https','127.0.0.1'))
        engine=create_engine(target)
        self.addCleanup(engine.dispose)
        owners=[uuid4() for _ in range(3)]
        tokens=[]
        with Session(engine) as db,db.begin():
            for uid,role in zip(owners,['author','admin','corrector']):
                db.execute(text("""INSERT INTO users(uid,phone,email,password,firstname,surname,patronymic,
                  monc,holy_orders,role,user_image,status,register_date,is_deleted)
                  VALUES(:id,:phone,:email,'fixture-only','Тест','','',false,false,999,'fixture','offline',now(),false)"""),
                  {'id':uid,'phone':str(uid),'email':f'{uid}@example.test'})
                db.execute(text('INSERT INTO editor_grants(user_uid,editor_role) VALUES(:uid,:role)'),{'uid':uid,'role':role})
                tokens.append(issue_after_verified_login(db,uid))
        def cleanup_rows():
            with engine.begin() as conn:
                conn.execute(text('DELETE FROM research_revisions WHERE research_id IN (SELECT id FROM researches WHERE owner_uid=ANY(:ids))'),{'ids':owners})
                conn.execute(text('DELETE FROM researches WHERE owner_uid=ANY(:ids)'),{'ids':owners})
        def cleanup():
            cleanup_rows()
            with engine.begin() as conn:
                conn.execute(text('DELETE FROM users WHERE uid=ANY(:ids)'),{'ids':owners})
        self.addCleanup(cleanup)
        base='/api/editor/researches'; public='/api/public/v1/sites/logos'
        def call(method,path,status,body=None,*,account=0,actor='default',origin_header=origin):
            headers={'Origin':origin_header}
            if account is not None:
                headers['Cookie']='__Secure-logos-editor='+tokens[account]
                if actor=='default': actor=str(owners[account])
            if actor not in ('default',None): headers['X-Logos-Research-Actor']=actor
            raw=None
            if body is not None:
                raw=json.dumps(body).encode();headers['Content-Type']='application/json'
            opener=build_opener(ProxyHandler({}),HTTPSHandler(context=ssl.create_default_context(cafile=os.environ['LOGOS_EDITOR_TEST_CERT'])))
            try:
                answer=opener.open(Request(origin+path,method=method,data=raw,headers=headers),timeout=15)
            except HTTPError as exc:
                answer=exc
            with answer:
                raw=answer.read();self.assertIn(answer.status,(status,) if isinstance(status,int) else status,(method,path,answer.status,raw[:200]))
                data=json.loads(raw) if answer.headers.get('Content-Type','').startswith('application/json') else raw
                if path.startswith(base) and answer.status in (200,201,401,403,404,409,422):
                    self.assertEqual(answer.headers.get('Cache-Control'),'no-store')
                return data
        marker='исследованиеприватность'+uuid4().hex
        fields={'title':marker,'initial_intent':'Первоначальная мысль','subject':'','motivation':'','overview':'<script>private text</script>',
                'next_action':'','readiness':'','type_id':None,'priority':0,'status':'idea'}
        payload={**fields,'uid':str(uuid4())};identifier=payload['uid'];entry=base+'/'+identifier
        editable={k:v for k,v in fields.items() if k!='initial_intent'}
        def snap():
            with engine.connect() as conn:
                return tuple(conn.execute(text(sql),{'ids':owners}).scalars().all() for sql in (
                    'SELECT to_jsonb(t)::text FROM researches t WHERE owner_uid=ANY(:ids) ORDER BY id',
                    'SELECT to_jsonb(t)::text FROM research_revisions t WHERE actor_uid=ANY(:ids) ORDER BY research_id,version'))
        before=snap()
        call('GET',base,401,account=None)
        call('POST',base,422,payload,actor=None)
        call('POST',base,403,payload,origin_header='https://invalid.example')
        call('POST',base,403,payload,account=2)
        self.assertEqual(call('POST',base,409,payload,account=1,actor=str(owners[0]))['code'],'research_actor_mismatch')
        for bad in ({**payload,'priority':True},{**payload,'status':'archived'},{**payload,'type_id':str(uuid4())},{**payload,'title':' ','initial_intent':' '},{**payload,'overview':'x'*16001}):
            call('POST',base,422,bad)
        self.assertEqual(snap(),before)
        types=call('GET',base+'/types',200)['items'];self.assertTrue(types)
        payload['type_id']=types[0]['id'];editable['type_id']=types[0]['id']
        first=call('POST',base,201,payload);self.assertEqual(first['version'],1);self.assertEqual(first['initial_intent'],fields['initial_intent'])
        idem=snap();self.assertEqual(call('POST',base,200,payload),first);self.assertEqual(snap(),idem)
        call('POST',base,409,{**payload,'title':'Другое'});call('POST',base,409,payload,account=1)
        for path in (entry,entry+'/history',entry+'/history/1'):
            call('GET',path,404,account=1)
            self.assertEqual(call('GET',path,409,account=1,actor=str(owners[0]))['code'],'research_actor_mismatch')
        self.assertEqual(call('GET',base,200,account=1)['items'],[])
        self.assertEqual(call('GET',base+'?priority=0&status=idea',200)['items'][0]['title'],marker)
        update={'operation':'revise','expected_version':1,'fields':{**editable,'status':'collecting','priority':90,'overview':'Ручная правка'}}
        call('PUT',entry,404,update,account=1);call('PUT',entry,409,update,account=1,actor=str(owners[0]))
        call('PUT',entry,422,{**update,'fields':{**update['fields'],'initial_intent':'Подмена'}})
        self.assertEqual(snap(),idem)
        def compete(value):
            return call('PUT',entry,(200,409),{**update,'fields':{**update['fields'],'overview':value}})
        with ThreadPoolExecutor(2) as pool:
            results=list(pool.map(compete,['Ручная A','Ручная B']))
        self.assertEqual(sum(r.get('version')==2 for r in results),1)
        changed=call('GET',entry,200);self.assertEqual(changed['version'],2);self.assertEqual(changed['initial_intent'],fields['initial_intent'])
        self.assertEqual(call('GET',entry+'/history/1',200),first)
        self.assertEqual(call('POST',base,200,payload),changed)
        no_op={'operation':'revise','expected_version':2,'fields':{k:changed[k] for k in editable}}
        self.assertEqual(call('PUT',entry,200,no_op),changed)
        history=call('GET',entry+'/history',200)['items'];self.assertEqual([r['version'] for r in history],[2,1])
        archived=call('PUT',entry,200,{'operation':'archive','expected_version':2});self.assertEqual((archived['status'],archived['previous_status']),('archived','collecting'))
        call('PUT',entry,409,{**update,'expected_version':3})
        restored=call('PUT',entry,200,{'operation':'restore','expected_version':3});self.assertEqual((restored['status'],restored['previous_status'],restored['version']),('collecting',None,4))
        blank={**payload,'uid':str(uuid4()),'title':'','initial_intent':'Первоначальный замысел без названия','priority':100}
        unnamed=call('POST',base,201,blank);self.assertEqual(unnamed['title'],'');self.assertEqual(unnamed['initial_intent'],blank['initial_intent'])
        blanklist=call('GET',base+'?priority=100',200)['items'];self.assertEqual(blanklist[0]['label'],blank['initial_intent'])
        self.assertEqual(call('POST',base,200,blank),unnamed)
        named=call('PUT',base+'/'+blank['uid'],200,{'operation':'revise','expected_version':1,'fields':{k:('Название позже' if k=='title' else blank[k]) for k in editable}})
        self.assertEqual((named['title'],named['initial_intent'],named['version']),('Название позже',blank['initial_intent'],2))
        self.assertEqual(call('GET',base+'/'+blank['uid']+'/history/1',200),unnamed)
        only_title={**payload,'uid':str(uuid4()),'title':'Только название','initial_intent':''}
        call('POST',base,201,only_title)
        call('PUT',base+'/'+only_title['uid'],422,{'operation':'revise','expected_version':1,'fields':{k:('' if k=='title' else only_title[k]) for k in editable}})
        for i in range(31):
            call('POST',base,201,{**payload,'uid':str(uuid4()),'title':f'{marker}-{i}','priority':50})
        page=call('GET',base+'?priority=50',200);self.assertEqual(len(page['items']),30);self.assertTrue(page['before'])
        tail=call('GET',base+'?'+urlencode({'priority':'50','before':page['before']}),200);self.assertEqual(len(tail['items']),1);self.assertFalse(tail['before'])
        self.assertFalse(set(r['id'] for r in page['items']) & set(r['id'] for r in tail['items']))
        for path in (public+'/publications',public+'/publications?'+urlencode({'q':marker}),public+'/bootstrap',public+'/collections',public+'/sources',public+'/researches',public+'/researches/'+identifier):
            result=call('GET',path,(200,404),account=None);self.assertNotIn(marker,json.dumps(result,ensure_ascii=False))
        with engine.connect() as conn:
            self.assertFalse(conn.scalar(text('SELECT count(*) FROM publications WHERE title LIKE :p'),{'p':marker+'%'}))
        with Session(engine) as db,db.begin():
            revoke_editor_session(db,tokens[0])
        call('GET',entry,401);call('PUT',entry,401,{'operation':'archive','expected_version':4})
        cfg=Config('alembic.ini')
        with self.assertRaises(DBAPIError): command.downgrade(cfg,'logos_0022_article_import')
        call('GET',entry,404,account=1)
        cleanup_rows()
        try: command.downgrade(cfg,'logos_0022_article_import')
        finally: command.upgrade(cfg,'head')
        self.assertEqual(call('GET',base,200,account=1)['items'],[])
