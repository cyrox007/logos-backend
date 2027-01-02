"""M07 exact original note and evidence revision, private workflow and actual HTTP."""
import json,os,ssl
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import build_opener,HTTPSHandler,ProxyHandler,Request
from unittest import TestCase
from uuid import uuid4
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine,text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from sqlalchemy.exc import DBAPIError
from components.auth.editor_sessions import issue_after_verified_login

class Claims(TestCase):
    def test_exact_origin_evidence_and_private_workflow(self):
        target=make_url(os.environ['LOGOS_EDITOR_TEST_DSN']);origin=os.environ['LOGOS_EDITOR_TEST_HTTPS']
        self.assertEqual(target.host,'127.0.0.1');self.assertTrue(target.database.endswith('_test'));self.assertEqual((urlsplit(origin).scheme,urlsplit(origin).hostname),('https','127.0.0.1'))
        engine=create_engine(target);self.addCleanup(engine.dispose)
        scripts=ScriptDirectory.from_config(Config('alembic.ini'))
        self.assertEqual(scripts.get_revision('logos_0028_research_claims').down_revision,'logos_0027_private_sources')
        with engine.connect() as c:self.assertEqual(c.scalars(text('SELECT version_num FROM alembic_version')).all(),[scripts.get_current_head()])
        self.assertIn('logos_0028_research_claims',[r.revision for r in scripts.walk_revisions()])
        owners=[uuid4(),uuid4(),uuid4()];tokens=[];source=uuid4();marker='private-claim-'+uuid4().hex
        with Session(engine) as db,db.begin():
            for uid,role in zip(owners,['author','admin','corrector']):
                db.execute(text("""INSERT INTO users(uid,phone,email,password,firstname,surname,patronymic,monc,holy_orders,role,user_image,status,register_date,is_deleted) VALUES(:id,:phone,:email,'fixture-only','Тест','','',false,false,999,'fixture','offline',now(),false)"""),{'id':uid,'phone':str(uid),'email':f'{uid}@example.test'})
                db.execute(text('INSERT INTO editor_grants(user_uid,editor_role) VALUES(:uid,:role)'),{'uid':uid,'role':role});tokens.append(issue_after_verified_login(db,uid))
            db.execute(text("INSERT INTO editorial_sources(id,description,url,archive_reference,version) VALUES(:id,'Fixture common','https://example.test/','',1)"),{'id':source})
        def cleanup():
            with engine.begin() as c:
                v={'owners':owners,'source':source};claims="SELECT c.id FROM research_claims c JOIN researches r ON r.id=c.research_id WHERE r.owner_uid=ANY(:owners)"
                uses="SELECT u.id FROM research_source_uses u JOIN researches r ON r.id=u.research_id WHERE r.owner_uid=ANY(:owners)"
                c.execute(text('DELETE FROM research_claim_evidence WHERE claim_id IN ('+claims+')'),v)
                c.execute(text('DELETE FROM research_claim_revisions WHERE claim_id IN ('+claims+')'),v)
                c.execute(text('DELETE FROM research_claims WHERE id IN ('+claims+')'),v)
                c.execute(text('DELETE FROM research_source_use_revisions WHERE use_id IN ('+uses+')'),v)
                c.execute(text('DELETE FROM research_source_uses WHERE id IN ('+uses+')'),v)
                c.execute(text('DELETE FROM editorial_sources WHERE id=:source'),v)
                c.execute(text('DELETE FROM research_revisions WHERE research_id IN (SELECT id FROM researches WHERE owner_uid=ANY(:owners))'),v)
                c.execute(text('DELETE FROM researches WHERE owner_uid=ANY(:owners)'),v)
                c.execute(text('DELETE FROM author_note_revisions WHERE note_id IN (SELECT id FROM author_notes WHERE owner_uid=ANY(:owners))'),v)
                c.execute(text('DELETE FROM author_notes WHERE owner_uid=ANY(:owners)'),v)
                c.execute(text('DELETE FROM users WHERE uid=ANY(:owners)'),v)
        self.addCleanup(cleanup)
        def call(method,path,status,body=None,account=0,actor='default',origin_header=origin):
            h={'Origin':origin_header};raw=None
            if account is not None:
                h['Cookie']='__Secure-logos-editor='+tokens[account]
                if actor=='default':actor=str(owners[account])
            if actor not in ('default',None):h['X-Logos-Research-Actor']=actor
            if body is not None:raw=json.dumps(body,ensure_ascii=False).encode();h['Content-Type']='application/json'
            opener=build_opener(ProxyHandler({}),HTTPSHandler(context=ssl.create_default_context(cafile=os.environ['LOGOS_EDITOR_TEST_CERT'])))
            try:r=opener.open(Request(origin+path,method=method,data=raw,headers=h),timeout=15)
            except HTTPError as exc:r=exc
            with r:
                raw=r.read();self.assertIn(r.status,(status,) if isinstance(status,int) else status,(method,path,r.status,raw[:200]))
                return json.loads(raw) if r.headers.get('Content-Type','').startswith('application/json') else raw
        base='/api/editor/researches';notes='/api/editor/notes';pub='/api/public/v1/sites/logos'
        initial=call('GET',pub+'/publications',200,account=None)
        def research(title,account=0):
            return call('POST',base,201,{'uid':str(uuid4()),'title':title,'initial_intent':'Fixture','subject':'','motivation':'','overview':'','next_action':'','readiness':'','type_id':None,'priority':None,'status':'idea'},account=account)['id']
        a=research('A');a2=research('A2');b=research('B',1)
        fields={'title':'','content':marker,'content_format':'text','provenance_kind':None,'provenance_detail':'','observed_at':None}
        note=call('POST',notes,201,{'uid':str(uuid4()),**fields});foreign=call('POST',notes,201,{'uid':str(uuid4()),**fields},account=1)
        call('PUT',notes+'/'+note['id'],200,{'operation':'revise','expected_version':1,'fields':{**fields,'content':'Newer revision'}})
        original=call('GET',notes+'/'+note['id']+'/history/1',200)
        values={'kind':'hypothesis','title':'','state':'open','verification':'unknown','priority':None,'position':10,'outcome':'','due_on':None,'evidence':[]}
        create={'uid':str(uuid4()),'note_id':note['id'],'note_version':1,**values}
        path=base+'/'+a+'/claims';first=call('POST',path,201,create);cid=first['id'];entry=path+'/'+cid
        self.assertEqual(first['note_version'],1);self.assertNotIn(marker,json.dumps(first));self.assertEqual(call('POST',path,200,create),first)
        call('POST',path,409,{**create,'title':'Different'});call('POST',path,404,{**create,'uid':str(uuid4()),'note_id':foreign['id']})
        call('POST',path,404,{**create,'uid':str(uuid4()),'note_version':99})
        call('GET',entry,404,account=1);call('GET',entry,401,account=None);call('GET',entry,409,account=1,actor=str(owners[0]));call('POST',path,403,create,origin_header='https://invalid.test')
        call('PUT',entry,422,{**values,'note_id':note['id'],'expected_version':1})
        use={'uid':str(uuid4()),'source_id':str(source),'source_version':1,'locator':{'type':'other','detail':'fixture'},'mode':'observation','verification':'pending','verification_note':'','note_id':None}
        use_route=base+'/'+a+'/sources';u=call('POST',use_route,201,use);u2=call('POST',base+'/'+a2+'/sources',201,{**use,'uid':str(uuid4())})
        ref={'use_id':u['id'],'use_version':1,'purpose':'supports'}
        call('PUT',entry,422,{**values,'verification':'verified','outcome':'Checked','evidence':[ref],'expected_version':1})
        call('PUT',entry,404,{**values,'evidence':[{'use_id':u2['id'],'use_version':1,'purpose':'context'}],'expected_version':1})
        partial=call('PUT',entry,200,{**values,'state':'in_progress','verification':'partial','priority':70,'outcome':'Partial check','evidence':[ref],'expected_version':1});self.assertEqual(partial['version'],2)
        next_use=call('PUT',use_route+'/'+u['id'],200,{**{k:use[k] for k in ('locator','mode','verification','verification_note','note_id')},'verification':'verified','verification_note':'Checked manually','expected_version':1})
        self.assertEqual(next_use['version'],2);self.assertEqual(call('GET',entry,200)['evidence'],[ref])
        verified=call('PUT',entry,200,{**values,'state':'completed','verification':'verified','priority':70,'position':2,'outcome':'Checked manually','evidence':[{**ref,'use_version':2}],'expected_version':2})
        self.assertEqual(verified['version'],3);self.assertEqual(call('GET',entry+'/history/2',200),partial);self.assertEqual(call('GET',entry+'/history/1',200),first)
        self.assertEqual([x['version'] for x in call('GET',entry+'/history',200)['items']],[3,2,1])
        self.assertEqual(call('GET',path+'?state=completed',200)['items'],[verified])
        self.assertEqual(call('GET',path+'?state=open',200)['items'],[])
        call('PUT',entry,409,{**values,'expected_version':2})
        self.assertEqual(call('GET',notes+'/'+note['id']+'/history/1',200),original);self.assertEqual(call('GET',notes+'/'+note['id'],200)['content'],'Newer revision')
        call('GET',pub+'/researches/'+a+'/claims',404,account=None);self.assertEqual(call('GET',pub+'/publications',200,account=None),initial)
        with self.assertRaises(DBAPIError):command.downgrade(Config('alembic.ini'),'logos_0027_private_sources')
        cleanup();command.downgrade(Config('alembic.ini'),'logos_0027_private_sources');command.upgrade(Config('alembic.ini'),'head')
