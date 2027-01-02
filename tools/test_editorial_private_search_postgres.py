"""M12 real owner-only FTS current revisions, index rehearsal and no public leakage."""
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

class PrivateSearch(TestCase):
    def test_private_search_current_acl_and_indexes(self):
        target=make_url(os.environ['LOGOS_EDITOR_TEST_DSN']);origin=os.environ['LOGOS_EDITOR_TEST_HTTPS']
        self.assertEqual(target.host,'127.0.0.1');self.assertTrue(target.database.endswith('_test'));self.assertEqual((urlsplit(origin).scheme,urlsplit(origin).hostname),('https','127.0.0.1'))
        engine=create_engine(target);self.addCleanup(engine.dispose)
        scripts=ScriptDirectory.from_config(Config('alembic.ini'))
        self.assertEqual(scripts.get_revision('logos_0028_research_claims').down_revision,'logos_ai09_external_grants')
        with engine.connect() as c:self.assertEqual(c.scalars(text('SELECT version_num FROM alembic_version')).all(),[scripts.get_current_head()])
        self.assertIn('logos_0028_research_claims',[r.revision for r in scripts.walk_revisions()])
        owners=[uuid4(),uuid4(),uuid4()];tokens=[];source=uuid4();marker='доказательство'; sentinel='уникальныйархив'+uuid4().hex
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
                c.execute(text('DELETE FROM research_source_revisions WHERE source_id IN (SELECT id FROM editorial_sources WHERE owner_uid=ANY(:owners))'),v)
                c.execute(text('DELETE FROM research_source_details WHERE source_id IN (SELECT id FROM editorial_sources WHERE owner_uid=ANY(:owners))'),v)
                c.execute(text('DELETE FROM editorial_sources WHERE owner_uid=ANY(:owners) OR id=:source'),v)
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
        search='/api/editor/research-search'
        def find(q=marker,kind='all',scope='active',sort='relevance',offset=0,account=0,status=200,**kwargs):
            return call('POST',search,status,{'query':q,'kind':kind,'scope':scope,'sort':sort,'offset':offset},account=account,**kwargs)
        a=research('A '+marker);b=research('B '+marker,1)
        fields={'title':'','content':f'<p>Новые {marker} в тексте</p>','content_format':'html','provenance_kind':None,'provenance_detail':'','observed_at':None}
        note=call('POST',notes,201,{'uid':str(uuid4()),**fields});foreign=call('POST',notes,201,{'uid':str(uuid4()),**fields},account=1)
        private={'uid':str(uuid4()),'description':'Частный каталог '+marker,'url':'','archive_reference':'','work_title':'','edition':'','kind':'other','provenance':'Собственное описание','rights':'private','access_note':''}
        personal=call('POST','/api/editor/research-sources',201,private)
        call('POST','/api/editor/research-sources',201,{**private,'uid':str(uuid4())},account=1)
        use={'uid':str(uuid4()),'source_id':personal['id'],'source_version':1,'locator':{'type':'other','detail':marker+' стр. 87'},'mode':'observation','verification':'pending','verification_note':'Проверка','note_id':None}
        witness=call('POST',base+'/'+a+'/sources',201,use)
        claim=call('POST',base+'/'+a+'/claims',201,{'uid':str(uuid4()),'note_id':note['id'],'note_version':1,'kind':'hypothesis','title':'Мысль '+marker,'state':'open','verification':'unknown','priority':None,'position':10,'outcome':'','due_on':None,'evidence':[]})
        exact={a,note['id'],personal['id'],witness['id'],claim['id']}
        result=find('доказательства');self.assertEqual({x['id'] for x in result['items']},exact);self.assertEqual({x['kind'] for x in result['items']},{'research','note','source','witness','claim'})
        self.assertNotIn(b,json.dumps(result));self.assertNotIn(foreign['id'],json.dumps(result));self.assertNotIn(a,json.dumps(find(account=1)));self.assertNotIn(note['id'],json.dumps(find(account=1)));self.assertEqual(find(account=2)['items'],[])
        for kind,n in [('research',a),('note',note['id']),('source',personal['id']),('witness',witness['id']),('claim',claim['id'])]:self.assertEqual([x['id'] for x in find(kind=kind)['items']],[n])
        self.assertEqual(find('p',kind='note')['items'],[])
        find(account=None,status=401);find(account=1,actor=str(owners[0]),status=409);find(actor=None,status=422);find(origin_header='https://invalid.test',status=403)
        find(q='x'*161,status=422);find(offset=401,status=422);find(q='и',kind='all');self.assertEqual(find(q='и')['items'],[])
        # Historical text remains stored, never searchable after current replacement.
        call('PUT',notes+'/'+note['id'],200,{'operation':'revise','expected_version':1,'fields':{**fields,'content':'<p>Иная текущая редакция</p>'}})
        self.assertNotIn(note['id'],{x['id'] for x in find()['items']});self.assertTrue(call('GET',notes+'/'+note['id']+'/history/1',200)['content'].startswith('<p>Новые'))
        call('PUT',base+'/'+a,200,{'operation':'archive','expected_version':1})
        self.assertEqual({x['id'] for x in find()['items']},{personal['id']})
        self.assertEqual({x['id'] for x in find(scope='archived')['items']},{a,witness['id'],claim['id']})
        call('PUT',notes+'/'+note['id'],200,{'operation':'trash','expected_version':2});self.assertEqual(find(q='редакция',scope='trashed',kind='note')['items'][0]['id'],note['id'])
        self.assertEqual(find(q='редакция',scope='all',kind='note')['items'],[])
        # Current source text, deterministic pages, distinct owners, real indexed corpus.
        with engine.begin() as c:
            for i in range(1200):
                identifier=uuid4();owner=owners[0] if i<45 else owners[1]
                c.execute(text("INSERT INTO author_notes(id,owner_uid,title,content,content_format,provenance_kind,provenance_detail,status,version,creation_hash) VALUES(:id,:owner,:title,:body,'text',NULL,'','active',1,:hash)"),{'id':identifier,'owner':owner,'title':f'Пагинация {i:04}','body':sentinel if i<80 else 'Другое синтетическое слово','hash':'0'*64})
            c.execute(text('ANALYZE author_notes'))
        ids=[]
        for off in (0,20,40):
            page=find(q=sentinel,kind='note',sort='title',offset=off);ids.extend(x['id'] for x in page['items']);self.assertEqual(page['next_offset'],off+20 if off<40 else None)
        self.assertEqual(len(ids),45);self.assertEqual(len(set(ids)),45)
        from components.editorial_private_search import expressions,vector,CONFIG
        with engine.connect() as c:
            c.execute(text('SET LOCAL enable_seqscan=off'))
            plan='\n'.join(c.scalars(text(f"EXPLAIN (ANALYZE,BUFFERS) SELECT n.id FROM author_notes n WHERE n.owner_uid=:owner AND {vector(expressions()['note'])} @@ plainto_tsquery({CONFIG},:q)"),{'owner':owners[0],'q':sentinel}))
            # On 45 owner rows the planner legitimately chooses owner B-tree.
            self.assertIn('owner_uid',plan)
            gin_plan='\n'.join(c.scalars(text(f"EXPLAIN (ANALYZE,BUFFERS) SELECT n.id FROM author_notes n WHERE {vector(expressions()['note'])} @@ plainto_tsquery({CONFIG},:q)"),{'q':sentinel}))
            self.assertIn('ix_private_fts_note',gin_plan)
            self.assertEqual(c.scalar(text("SELECT count(*) FROM pg_indexes WHERE indexname LIKE 'ix_private_fts_%'")),6)
            print('M12 index rehearsal: synthetic 1200 notes, 45 owner matches, six expression indexes; actual GIN plan verified',flush=True)
        config=Config('alembic.ini');command.downgrade(config,'logos_0030_change_proposals')
        with engine.connect() as c:self.assertEqual(c.scalar(text("SELECT count(*) FROM pg_indexes WHERE indexname LIKE 'ix_private_fts_%'")),0)
        import time
        stamp=time.monotonic();command.upgrade(config,'head');elapsed=time.monotonic()-stamp
        with engine.connect() as c:
            size=c.scalar(text("SELECT sum(pg_relation_size(indexname::regclass)) FROM pg_indexes WHERE indexname LIKE 'ix_private_fts_%'"));print(f'M12 backfill: {elapsed:.3f}s, index bytes {size}',flush=True)
        self.assertEqual({x['id'] for x in find(q=sentinel,kind='note',sort='title')['items']},set(ids[:20]))
        # Private search route is absent from public namespace, query not in URL.
        from pathlib import Path
        http_log=Path(os.environ['LOGOS_EDITOR_TEST_LOG']).read_text(encoding='utf-8',errors='replace')
        self.assertNotIn(sentinel,http_log)
        denied=call('POST','/api/public/v1/sites/logos/research-search',405,{'query':marker},account=None)
        self.assertNotIn(ids[0],repr(denied))
        call('GET','/api/public/v1/sites/logos/research-search',404,account=None)
        self.assertEqual(call('GET',pub+'/publications',200,account=None),initial)
        from urllib.parse import quote
        public_result=call('GET',pub+'/publications?q='+quote(sentinel),200,account=None)
        self.assertEqual(public_result['items'],[]);self.assertEqual(public_result['pagination']['total'],0)
        self.assertNotIn(ids[0],repr(public_result))
        with engine.begin() as c:c.execute(text('UPDATE editor_grants SET blocked=true WHERE user_uid=:uid'),{'uid':owners[1]})
        find(account=1,status=401)
