"""M04: real owner-scoped link ACL and no target/public changes on synthetic PG/HTTPS."""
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
from components.editorial_metadata import write_registry


class ResearchLinks(TestCase):
    def test_links_acl_revision_and_public_invariance(self):
        target=make_url(os.environ['LOGOS_EDITOR_TEST_DSN']);origin=os.environ['LOGOS_EDITOR_TEST_HTTPS']
        self.assertEqual(target.host,'127.0.0.1');self.assertTrue(target.database.endswith('_test'));self.assertEqual((urlsplit(origin).scheme,urlsplit(origin).hostname),('https','127.0.0.1'))
        engine=create_engine(target);self.addCleanup(engine.dispose);owners=[uuid4() for _ in range(3)];tokens=[];pubs=[uuid4(),uuid4()];prefix='links-'+uuid4().hex;work=None
        with Session(engine) as db,db.begin():
            for uid,role in zip(owners,['author','admin','corrector']):
                db.execute(text("""INSERT INTO users(uid,phone,email,password,firstname,surname,patronymic,monc,holy_orders,role,user_image,status,register_date,is_deleted) VALUES(:id,:phone,:email,'fixture-only','Тест','','',false,false,999,'fixture','offline',now(),false)"""),{'id':uid,'phone':str(uid),'email':f'{uid}@example.test'})
                db.execute(text('INSERT INTO editor_grants(user_uid,editor_role) VALUES(:uid,:role)'),{'uid':uid,'role':role});tokens.append(issue_after_verified_login(db,uid))
            for i,uid in enumerate(pubs):
                db.execute(text("INSERT INTO publications(id,slug,title,content,source_type,is_published,published_at,owner_uid) VALUES(:id,:slug,:title,'<p>fixture</p>','article',false,NULL,:owner)"),{'id':uid,'slug':prefix+'-'+str(i),'title':'Материал '+str(i),'owner':owners[i]})
            work=write_registry(db,'works',{'title':'Стендовое произведение','kind':'literature','year':None,'genre':'','creators':'','characters':'','questions':'Не менять'} )['id']
        def cleanup_links():
            with engine.begin() as conn:
                params={'owners':owners}
                conn.execute(text('DELETE FROM research_link_events WHERE research_id IN (SELECT id FROM researches WHERE owner_uid=ANY(:owners))'),params)
                conn.execute(text('DELETE FROM research_links WHERE research_id IN (SELECT id FROM researches WHERE owner_uid=ANY(:owners))'),params)
                conn.execute(text('UPDATE researches SET links_version=0 WHERE owner_uid=ANY(:owners)'),params)
        def cleanup():
            cleanup_links()
            with engine.begin() as conn:
                params={'owners':owners,'pubs':pubs,'work':work}
                conn.execute(text('DELETE FROM research_revisions WHERE research_id IN (SELECT id FROM researches WHERE owner_uid=ANY(:owners))'),params)
                conn.execute(text('DELETE FROM researches WHERE owner_uid=ANY(:owners)'),params)
                conn.execute(text('DELETE FROM author_note_revisions WHERE note_id IN (SELECT id FROM author_notes WHERE owner_uid=ANY(:owners))'),params)
                conn.execute(text('DELETE FROM author_notes WHERE owner_uid=ANY(:owners)'),params)
                conn.execute(text('DELETE FROM publications WHERE id=ANY(:pubs)'),params)
                conn.execute(text('DELETE FROM editorial_works WHERE id=:work'),params)
                conn.execute(text('DELETE FROM users WHERE uid=ANY(:owners)'),params)
        self.addCleanup(cleanup)
        base='/api/editor/researches';notes='/api/editor/notes';pub='/api/public/v1/sites/logos'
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
        def new_research(account,title):return call('POST',base,201,{'uid':str(uuid4()),'title':title,'initial_intent':'Оригинальная мысль','subject':'','motivation':'','overview':'','next_action':'','readiness':'','type_id':None,'priority':None,'status':'idea'},account=account)
        def new_note(account):return call('POST',notes,201,{'uid':str(uuid4()),'title':'','content':'Закрытая заметка','content_format':'text','provenance_kind':None,'provenance_detail':'','observed_at':None},account=account)
        a=new_research(0,'A');a2=new_research(0,'A2');b=new_research(1,'B');na=new_note(0);nb=new_note(1)
        entry=base+'/'+a['id']+'/links';options=base+'/'+a['id']+'/link-options';entry2=base+'/'+a2['id']+'/links';bentry=base+'/'+b['id']+'/links'
        marker='закрытаясвязь'+uuid4().hex
        def link(version,kind,target,role='reference',position=0):return {'operation':'link','expected_version':version,'kind':kind,'target_id':str(target),'role':role,'position':position,'locator':marker}
        def public_snapshot():
            with engine.connect() as conn:
                return (conn.execute(text('SELECT to_jsonb(p)::text FROM publications p WHERE id=ANY(:ids) ORDER BY id'),{'ids':pubs}).scalars().all(),conn.scalar(text('SELECT to_jsonb(w)::text FROM editorial_works w WHERE id=:id'),{'id':work}))
        stable=public_snapshot();initial_public=call('GET',pub+'/publications',200,account=None)
        call('GET',entry,401,account=None);call('GET',entry,404,account=1);call('GET',options+'?kind=note',404,account=1);call('GET',entry,409,account=1,actor=str(owners[0]));call('PUT',entry,409,link(0,'note',na['id']),account=1,actor=str(owners[0]));call('PUT',entry,422,link(0,'note',na['id']),actor=None);call('PUT',entry,403,link(0,'note',na['id']),origin_header='https://invalid.example')
        self.assertEqual(call('GET',entry,200),{'research_id':a['id'],'version':0,'items':[],'last_change':None})
        available=call('GET',options+'?kind=note',200);self.assertEqual([x['id'] for x in available['items']],[na['id']]);self.assertNotIn(na['content'],json.dumps(available,ensure_ascii=False))
        research_options=call('GET',options+'?kind=research',200);self.assertIn(a2['id'],[x['id'] for x in research_options['items']]);self.assertNotIn(b['id'],[x['id'] for x in research_options['items']]);self.assertNotIn(a['id'],[x['id'] for x in research_options['items']])
        publication_options=call('GET',options+'?kind=publication',200);self.assertIn(str(pubs[0]),[x['id'] for x in publication_options['items']]);self.assertNotIn(str(pubs[1]),[x['id'] for x in publication_options['items']])
        for invalid in (link(0,'note',nb['id']),link(0,'research',b['id'],'related'),link(0,'research',a['id'],'related'),link(0,'publication',pubs[1]),link(0,'work',uuid4())):call('PUT',entry,404,invalid)
        call('PUT',entry,422,link(0,'note',na['id'],'primary'));call('PUT',entry,422,{**link(0,'note',na['id']),'position':True});call('PUT',entry,422,{**link(0,'note',na['id']),'locator':'x'*1001})
        first=call('PUT',entry,200,link(0,'note',na['id'],'evidence',2));self.assertEqual(first['version'],1);self.assertEqual(len(first['items']),1);item=first['items'][0];self.assertEqual(item['target_id'],na['id'])
        self.assertEqual(call('PUT',entry,200,link(1,'note',na['id'],'evidence',2)),first);call('PUT',entry,409,link(1,'note',na['id'],'question',2));call('PUT',entry,409,link(0,'work',work));call('PUT',entry2,200,link(0,'note',na['id']))
        def compete(value):return call('PUT',entry,(200,409),value)
        with ThreadPoolExecutor(2) as pool:out=list(pool.map(compete,[link(1,'work',work,'primary',1),link(1,'publication',pubs[0],'candidate',3)]))
        self.assertEqual(sum(r.get('version')==2 for r in out),1)
        state=call('GET',entry,200);kind={r['kind'] for r in state['items']};missing='work' if 'work' not in kind else 'publication';state=call('PUT',entry,200,link(2,missing,work if missing=='work' else pubs[0],'primary',4));state=call('PUT',entry,200,link(3,'research',a2['id'],'related',5));self.assertEqual(len(state['items']),4)
        # Admin may read/link material under existing role grant; demotion to
        # author hides that foreign link and options without disclosing its ID.
        call('PUT',bentry,200,link(0,'publication',pubs[0],'reference'),account=1)
        with engine.begin() as conn:conn.execute(text("UPDATE editor_grants SET editor_role='author' WHERE user_uid=:uid"),{'uid':owners[1]})
        hidden=call('GET',bentry,200,account=1);self.assertEqual(hidden['items'],[]);self.assertIsNone(hidden['last_change']);self.assertNotIn(str(pubs[0]),json.dumps(hidden));call('PUT',bentry,404,link(1,'publication',pubs[0]),account=1)
        # Archive freezes relations; restore preserves them, unlink only that
        # edge, never the note or its other research link.
        call('PUT',base+'/'+a['id'],200,{'operation':'archive','expected_version':1});call('PUT',entry,409,{'operation':'unlink','expected_version':4,'link_id':item['id']});call('PUT',base+'/'+a['id'],200,{'operation':'restore','expected_version':2})
        state=call('PUT',entry,200,{'operation':'unlink','expected_version':4,'link_id':item['id']});self.assertEqual(state['version'],5);self.assertEqual(state['last_change'],{'operation':'unlink','link_id':item['id'],'version':5});self.assertEqual(len(state['items']),3);self.assertEqual(call('GET',entry2,200)['items'][0]['target_id'],na['id']);self.assertEqual(call('GET',notes+'/'+na['id'],200),na);self.assertEqual(call('GET',base+'/'+a['id']+'/history/1',200),a)
        self.assertEqual(public_snapshot(),stable);self.assertEqual(call('GET',pub+'/publications',200,account=None),initial_public);self.assertNotIn(marker,json.dumps(call('GET',pub+'/publications?'+urlencode({'q':marker}),200,account=None),ensure_ascii=False));call('GET',pub+'/researches/'+a['id']+'/links',404,account=None)
        with engine.connect() as conn:
            events=conn.execute(text('SELECT version,operation,link FROM research_link_events WHERE research_id=:id ORDER BY version'),{'id':a['id']}).mappings().all();self.assertEqual([r['version'] for r in events],[1,2,3,4,5]);self.assertEqual(events[-1]['operation'],'unlink');self.assertTrue(all('label' not in r['link'] for r in events))
        cfg=Config('alembic.ini')
        with self.assertRaises(DBAPIError):command.downgrade(cfg,'logos_0024_author_notes')
        self.assertEqual(call('GET',entry,200)['version'],5);cleanup_links()
        try:command.downgrade(cfg,'logos_0024_author_notes')
        finally:command.upgrade(cfg,'head')
        self.assertEqual(call('GET',entry,200),{'research_id':a['id'],'version':0,'items':[],'last_change':None})
