"""M05 real local PostgreSQL/HTTPS: configurable directions and exact pinned revision isolation."""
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
from components.auth.editor_sessions import issue_after_verified_login


class Methodology(TestCase):
    def test_owner_registry_and_pinned_immutable_revisions(self):
        target=make_url(os.environ['LOGOS_EDITOR_TEST_DSN']);origin=os.environ['LOGOS_EDITOR_TEST_HTTPS'];self.assertEqual(target.host,'127.0.0.1');self.assertTrue(target.database.endswith('_test'));self.assertEqual((urlsplit(origin).scheme,urlsplit(origin).hostname),('https','127.0.0.1'))
        engine=create_engine(target);self.addCleanup(engine.dispose);owners=[uuid4() for _ in range(3)];tokens=[]
        with Session(engine) as db,db.begin():
            for uid,role in zip(owners,['author','admin','corrector']):
                db.execute(text("""INSERT INTO users(uid,phone,email,password,firstname,surname,patronymic,monc,holy_orders,role,user_image,status,register_date,is_deleted) VALUES(:id,:phone,:email,'fixture-only','Тест','','',false,false,999,'fixture','offline',now(),false)"""),{'id':uid,'phone':str(uid),'email':f'{uid}@example.test'})
                db.execute(text('INSERT INTO editor_grants(user_uid,editor_role) VALUES(:uid,:role)'),{'uid':uid,'role':role});tokens.append(issue_after_verified_login(db,uid))
        def cleanup_methodology():
            with engine.begin() as conn:
                args={'owners':owners}
                for sql in ('DELETE FROM research_methodology_events WHERE research_id IN (SELECT id FROM researches WHERE owner_uid=ANY(:owners))','DELETE FROM research_methodology_pins WHERE research_id IN (SELECT id FROM researches WHERE owner_uid=ANY(:owners))','UPDATE researches SET methodology_version=0 WHERE owner_uid=ANY(:owners)','DELETE FROM methodology_revisions WHERE methodology_id IN (SELECT id FROM methodologies WHERE owner_uid=ANY(:owners))','DELETE FROM methodologies WHERE owner_uid=ANY(:owners)','DELETE FROM research_direction_revisions WHERE direction_id IN (SELECT id FROM research_directions WHERE owner_uid=ANY(:owners))','DELETE FROM research_directions WHERE owner_uid=ANY(:owners)'):conn.execute(text(sql),args)
        def cleanup():
            cleanup_methodology()
            with engine.begin() as conn:
                conn.execute(text('DELETE FROM research_revisions WHERE research_id IN (SELECT id FROM researches WHERE owner_uid=ANY(:owners))'),{'owners':owners});conn.execute(text('DELETE FROM researches WHERE owner_uid=ANY(:owners)'),{'owners':owners});conn.execute(text('DELETE FROM users WHERE uid=ANY(:owners)'),{'owners':owners})
        self.addCleanup(cleanup)
        base='/api/editor/methodology/';dirs=base+'direction';methods=base+'methodology';research='/api/editor/researches';public='/api/public/v1/sites/logos'
        def call(method,path,status,body=None,account=0,actor='default',origin_header=origin):
            headers={'Origin':origin_header};raw=None
            if account is not None:
                headers['Cookie']='__Secure-logos-editor='+tokens[account]
                if actor=='default':actor=str(owners[account])
            if actor not in ('default',None):headers['X-Logos-Research-Actor']=actor
            if body is not None:raw=json.dumps(body,ensure_ascii=False).encode();headers['Content-Type']='application/json'
            opener=build_opener(ProxyHandler({}),HTTPSHandler(context=ssl.create_default_context(cafile=os.environ['LOGOS_EDITOR_TEST_CERT'])))
            try:r=opener.open(Request(origin+path,method=method,data=raw,headers=headers),timeout=15)
            except HTTPError as exc:r=exc
            with r:
                raw=r.read();self.assertIn(r.status,(status,) if isinstance(status,int) else status,(method,path,r.status,raw[:200]))
                return json.loads(raw) if r.headers.get('Content-Type','').startswith('application/json') else raw
        defaults=call('GET',dirs,200)['items'];self.assertEqual(len([d for d in defaults if d['is_default']]),4);default=defaults[0];self.assertEqual(call('GET',dirs,200,account=1)['items'],defaults)
        call('PUT',dirs+'/'+default['id'],403,{'operation':'revise','expected_version':1,'fields':{'name':'Не трогать','description':''}})
        marker='закрытаяметодология'+uuid4().hex;direction={'uid':str(uuid4()),'name':marker,'description':'Первоначальное описание'}
        call('POST',dirs,403,direction,account=2);call('POST',dirs,409,direction,account=1,actor=str(owners[0]));call('POST',dirs,422,direction,actor=None);call('POST',dirs,403,direction,origin_header='https://invalid.example');call('POST',dirs,422,{**direction,'name':' '})
        custom=call('POST',dirs,201,direction);self.assertEqual(call('POST',dirs,200,direction),custom);call('POST',dirs,409,{**direction,'description':'different'});call('GET',dirs+'/'+custom['id'],404,account=1);self.assertEqual(call('GET',dirs,200,account=1)['items'],defaults)
        renamed=call('PUT',dirs+'/'+custom['id'],200,{'operation':'revise','expected_version':1,'fields':{'name':'Новое направление','description':'Правка'}});self.assertEqual(renamed['version'],2);self.assertEqual(call('GET',dirs+'/'+custom['id']+'/history/1',200),custom)
        method={'uid':str(uuid4()),'kind':'template','title':marker,'body':'Исходный текст <script>только текст</script>','checklist':['Критерий 1\nпродолжение одного пункта','Критерий 2'],'direction_id':custom['id'],'direction_version':1}
        call('POST',methods,404,method,account=1);call('POST',methods,404,{**method,'direction_version':99});call('POST',methods,422,{**method,'direction_version':None});call('POST',methods,422,{**method,'body':'','checklist':[]});call('POST',methods,422,{**method,'checklist':['x']*51})
        m=call('POST',methods,201,method);self.assertEqual(m['direction_reference'],{'pinned_name':marker,'pinned_version':1,'current_name':'Новое направление','current_version':2,'current_status':'active'});self.assertEqual(m['checklist'],method['checklist']);self.assertEqual(call('POST',methods,200,method),m);self.assertEqual(call('GET',methods,200,account=1)['items'],[]);call('GET',methods+'/'+m['id'],404,account=1);call('GET',methods+'/'+m['id']+'/history/1',404,account=1)
        def new_research(account,title):return call('POST',research,201,{'uid':str(uuid4()),'title':title,'initial_intent':'Оригинальный замысел','subject':'','motivation':'','overview':'','next_action':'','readiness':'','type_id':None,'priority':None,'status':'idea'},account=account)
        a=new_research(0,'A');b=new_research(0,'A2');foreign=new_research(1,'B');entries=[research+'/'+r['id']+'/methodology' for r in (a,b,foreign)]
        def pin(v,kind,uid,revision):return {'operation':'pin','expected_version':v,'kind':kind,'target_id':uid,'target_version':revision}
        call('PUT',entries[2],404,pin(0,'methodology',m['id'],1),account=1);call('PUT',entries[0],404,pin(0,'methodology',m['id'],1),account=1);call('PUT',entries[0],409,pin(0,'methodology',m['id'],1),account=1,actor=str(owners[0]))
        one=call('PUT',entries[0],200,pin(0,'methodology',m['id'],1));two=call('PUT',entries[1],200,pin(0,'methodology',m['id'],1));self.assertEqual(one['items'][0]['target_version'],1);self.assertEqual(two['items'][0]['target_version'],1);self.assertEqual(call('PUT',entries[0],200,pin(1,'methodology',m['id'],1)),one)
        fields={k:v for k,v in method.items() if k!='uid'}
        change={'operation':'revise','expected_version':1,'fields':{**fields,'title':'Новая методика','body':'Новая редакция','checklist':['Новый критерий'],'direction_version':2}}
        def compete(value):return call('PUT',methods+'/'+m['id'],(200,409),{**change,'fields':{**change['fields'],'body':value}})
        with ThreadPoolExecutor(2) as pool:out=list(pool.map(compete,['Ручная правка A','Ручная правка B']))
        self.assertEqual(sum(r.get('version')==2 for r in out),1);latest=call('GET',methods+'/'+m['id'],200);self.assertEqual(latest['version'],2);self.assertEqual(call('GET',methods+'/'+m['id']+'/history/1',200),m)
        self.assertEqual(call('GET',entries[0],200),one);self.assertEqual(call('GET',entries[1],200),two);self.assertEqual(one['items'][0]['label'],marker);call('PUT',entries[0],409,pin(1,'methodology',m['id'],2))
        # Explicit remove then pin new revision changes only A, never B.
        removed=call('PUT',entries[0],200,{'operation':'unpin','expected_version':1,'pin_id':one['items'][0]['id']});self.assertEqual(removed['last_change']['operation'],'unpin');new=call('PUT',entries[0],200,pin(2,'methodology',m['id'],2));self.assertEqual(new['items'][0]['label'],'Новая методика');self.assertEqual(new['items'][0]['target_version'],2);self.assertEqual(call('GET',entries[1],200),two)
        direct=call('PUT',entries[0],200,pin(3,'direction',custom['id'],1));self.assertTrue(any(x['kind']=='direction' and x['label']==marker and x['target_version']==1 for x in direct['items']));call('PUT',entries[2],200,pin(0,'direction',default['id'],1),account=1)
        call('PUT',dirs+'/'+custom['id'],200,{'operation':'archive','expected_version':2});archived_origin=call('GET',methods+'/'+m['id']+'/history/1',200);self.assertEqual(archived_origin['direction_reference'],{**m['direction_reference'],'current_status':'archived','current_version':3});self.assertEqual(archived_origin['checklist'],method['checklist']);self.assertEqual(call('GET',methods+'/'+m['id'],200)['direction_reference']['pinned_name'],'Новое направление');
        call('PUT',methods+'/'+m['id'],200,{'operation':'archive','expected_version':2});self.assertEqual(call('GET',entries[1],200),two);self.assertEqual(call('GET',methods+'/'+m['id']+'/history/1',200),archived_origin);call('PUT',entries[1],409,pin(1,'methodology',m['id'],3))
        call('PUT',research+'/'+a['id'],200,{'operation':'archive','expected_version':1});call('PUT',entries[0],409,{'operation':'unpin','expected_version':4,'pin_id':new['items'][0]['id']});self.assertEqual(call('GET',research+'/'+a['id']+'/history/1',200),a)
        for path in (public+'/publications',public+'/publications?'+urlencode({'q':marker}),public+'/bootstrap',public+'/sources',public+'/methodology'):
            self.assertNotIn(marker,json.dumps(call('GET',path,(200,404),account=None),ensure_ascii=False))
        with engine.connect() as conn:
            self.assertFalse(conn.scalar(text('SELECT count(*) FROM publications WHERE title=:marker'),{'marker':marker}))
        cfg=Config('alembic.ini')
        with self.assertRaises(DBAPIError):command.downgrade(cfg,'logos_0025_research_links')
        self.assertEqual(call('GET',entries[1],200),two);cleanup_methodology()
        try:command.downgrade(cfg,'logos_0025_research_links')
        finally:command.upgrade(cfg,'head')
        self.assertEqual(len(call('GET',dirs,200)['items']),4);self.assertEqual(call('GET',entries[0],200)['items'],[])
