"""M13.7.1 real HTTPS/PG: exact initial intent, permanent owner-scoped receipt."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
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
from components.editorial_research_import import MAX_OWNER_RECEIPTS,MAX_OWNER_BYTES,MAX_TOTAL_BYTES,MAX_TOTAL_RECEIPTS
from components import editorial_research as research
import json,os,ssl,subprocess,tempfile


def sha(raw):return sha256(raw).hexdigest()


class ResearchImport(TestCase):
    def test_exact_owner_origin_immutable_research_and_recovery(self):
        target=make_url(os.environ['LOGOS_EDITOR_TEST_DSN']);origin=os.environ['LOGOS_EDITOR_TEST_HTTPS']
        self.assertEqual(target.host,'127.0.0.1');self.assertTrue(target.database.endswith('_test'));self.assertEqual((urlsplit(origin).scheme,urlsplit(origin).hostname),('https','127.0.0.1'))
        engine=create_engine(target);self.addCleanup(engine.dispose);scripts=ScriptDirectory.from_config(Config('alembic.ini'));head=scripts.get_current_head()
        self.assertIn('logos_0037_research_import',[r.revision for r in scripts.walk_revisions()]);self.assertEqual(scripts.get_revision('logos_0037_research_import').down_revision,'logos_0036_note_docx_receipt')
        with engine.connect() as c:self.assertEqual(c.scalars(text('SELECT version_num FROM alembic_version')).all(),[head])
        owners=[uuid4(),uuid4(),uuid4(),uuid4()];tokens=[];marker='private-registry-import-'+uuid4().hex;root='/api/editor/research-imports';registry='/api/editor/researches';public='/api/public/v1/sites/logos'
        with Session(engine) as db,db.begin():
            for uid,role in zip(owners,['author','admin','corrector','author']):
                db.execute(text("""INSERT INTO users(uid,phone,email,password,firstname,surname,patronymic,monc,holy_orders,role,user_image,status,register_date,is_deleted) VALUES(:id,:phone,:email,'fixture-only','Fixture','','',false,false,999,'fixture','offline',now(),false)"""),{'id':uid,'phone':str(uid),'email':f'{uid}@example.invalid'})
                db.execute(text('INSERT INTO editor_grants(user_uid,editor_role) VALUES(:uid,:role)'),{'uid':uid,'role':role});tokens.append(issue_after_verified_login(db,uid))
        def cleanup():
            with engine.begin() as c:
                args={'owners':owners}
                c.execute(text('DELETE FROM research_registry_import_receipts WHERE owner_uid=ANY(:owners)'),args)
                c.execute(text('DELETE FROM research_revisions WHERE research_id IN (SELECT id FROM researches WHERE owner_uid=ANY(:owners))'),args)
                c.execute(text('DELETE FROM researches WHERE owner_uid=ANY(:owners)'),args)
                c.execute(text('DELETE FROM users WHERE uid=ANY(:owners)'),args)
        self.addCleanup(cleanup)
        def call(method,path,expected,body=None,who=0,actor='default',request_origin=origin,headers=False):
            h={'Origin':request_origin};raw=None
            if who is not None:
                h['Cookie']='__Secure-logos-editor='+tokens[who]
                if actor=='default':actor=str(owners[who])
            if actor not in ('default',None):h['X-Logos-Research-Actor']=actor
            if body is not None:raw=body if isinstance(body,bytes) else json.dumps(body,ensure_ascii=False).encode();h['Content-Type']='application/json'
            opener=build_opener(ProxyHandler({}),HTTPSHandler(context=ssl.create_default_context(cafile=os.environ['LOGOS_EDITOR_TEST_CERT'])))
            try:r=opener.open(Request(origin+path,method=method,data=raw,headers=h),timeout=15)
            except HTTPError as exc:r=exc
            with r:
                data=r.read();self.assertIn(r.status,(expected,) if isinstance(expected,int) else expected,(method,r.status))
                value=json.loads(data) if r.headers.get('Content-Type','').startswith('application/json') else data
                return (value,r.headers,r.status) if headers else value
        def payload(raw,tab='t.1',revision='r1',uid=None,**changes):
            return {'uid':uid or str(uuid4()),'provider':'google_docs_export','document_key':marker,'tab_key':tab,'logical_role':'initial_intent',
                    'source_revision':revision,'source_sha256':sha(raw.encode()),'format':'text','original':raw,
                    'metadata':{'title':'','type_id':None,'priority':7,'status':'idea'},**changes}
        def preview(p,status=200,**kw):return call('POST',root+'/preview',status,p,**kw)
        def commit(p,plan,status=201,**kw):return call('POST',root+'/commit',status,{**p,'preview_token':plan['preview_token']},**kw)
        def counts():
            with engine.connect() as c:
                return (c.scalar(text('SELECT count(*) FROM researches WHERE owner_uid=ANY(:owners)'),{'owners':owners}),
                        c.scalar(text('SELECT count(*) FROM research_registry_import_receipts WHERE owner_uid=ANY(:owners)'),{'owners':owners}),
                        c.scalar(text('SELECT count(*) FROM research_revisions WHERE research_id IN (SELECT id FROM researches WHERE owner_uid=ANY(:owners))'),{'owners':owners}))
        public_before=call('GET',public+'/publications',200,who=None);start=counts();source='  Замысел\r\nСохранить оригинал 😀 ' + marker + ' <script> plain text </script>'
        p=payload(source);plan=preview(p);self.assertEqual(plan['state'],'new');self.assertEqual(counts(),start)
        preview(p,401,who=None);preview(p,422,actor=None);preview(p,403,who=2);preview(p,409,who=1,actor=str(owners[0]));preview(p,403,request_origin='https://invalid.test')
        for bad in ({**p,'source_sha256':'0'*64},{**p,'format':'html'},{**p,'document_key':'https://example.test/secret'},payload('a'*8001),payload('   '),{**p,'metadata':{**p['metadata'],'status':'archived'}},{**p,'metadata':{'title':'Only'}}):preview(bad,422)
        call('POST',root+'/preview',400,b'{"uid":"a","uid":"b"}');call('POST',root+'/preview',400,b'{"metadata":NaN}');call('POST',root+'/preview',413,b'X'*(128*1024+1));
        commit(p,{'preview_token':'0'*64},409);commit(p,plan,409,who=1,actor=str(owners[0]));commit(p,plan,403,who=2);self.assertEqual(counts(),start)
        receipt=commit(p,plan);rid=receipt['research_id'];self.assertEqual(rid,p['uid']);self.assertEqual(receipt['target_version'],1);self.assertEqual(counts(),(1,1,1))
        original,h,_=call('GET',root+'/'+receipt['receipt_id']+'/original',200,headers=True);self.assertEqual(original['original'],source);self.assertEqual(original['source_sha256'],sha(source.encode()));self.assertIn('no-store',h['Cache-Control']);self.assertEqual(h['Cross-Origin-Resource-Policy'],'same-origin')
        saved=call('GET',registry+'/'+rid,200);self.assertEqual(saved['initial_intent'],source);self.assertEqual(saved['title'],'');self.assertEqual(saved['priority'],7);self.assertEqual(saved['overview'],'');self.assertEqual(call('GET',registry+'/'+rid+'/history/1',200)['initial_intent'],source)
        self.assertEqual(call('GET',root+'/'+receipt['receipt_id'],200),receipt);self.assertEqual(commit(p,plan,200),receipt)
        duplicate={**p,'uid':str(uuid4())};again=preview(duplicate);self.assertEqual(again['state'],'already_imported');self.assertEqual(commit(duplicate,again,200),receipt)
        for path in (root+'/'+receipt['receipt_id'],root+'/'+receipt['receipt_id']+'/original'):call('GET',path,404,who=1)
        call('GET',root+'?before='+receipt['receipt_id'],404,who=1);call('GET',root+'/'+receipt['receipt_id'],409,who=1,actor=str(owners[0]));self.assertEqual(call('GET',root,200,who=1)['items'],[])
        for changed in (payload(source+'!'),{**duplicate,'source_revision':'r2'},{**duplicate,'metadata':{**p['metadata'],'title':'Other label'}}):
            conflict=preview(changed);self.assertEqual(conflict['state'],'origin_conflict');commit(changed,conflict,409)
        # Independent owner may map same external origin, but no foreign UID collision or disclosed receipt.
        foreign={**p,'uid':str(uuid4())};fplan=preview(foreign,who=1);self.assertEqual(fplan['state'],'new');foreign_receipt=commit(foreign,fplan,who=1);self.assertNotEqual(foreign_receipt['research_id'],rid)
        collision=payload('Other owner collision',tab='foreign-collision',uid=rid);cplan=preview(collision,who=1);self.assertEqual(cplan['state'],'new');commit(collision,cplan,409,who=1)
        # Coincident manual record with identical uid and content cannot be claimed.
        manual_payload=payload('Previously authored',tab='manual');meta=manual_payload['metadata'];fields={**meta,'initial_intent':manual_payload['original'],'subject':'','motivation':'','overview':'','next_action':'','readiness':''}
        manual=call('POST',registry,201,{'uid':manual_payload['uid'],**fields});mplan=preview(manual_payload);commit(manual_payload,mplan,409);self.assertEqual(call('GET',registry+'/'+manual['id'],200),manual)
        # Manual editing and archive after initial import preserve original receipt.
        fields={k:saved[k] for k in research.EDIT_FIELDS};edited=call('PUT',registry+'/'+rid,200,{'operation':'revise','expected_version':1,'fields':{**fields,'title':'Manual title','overview':'Owner text'}})
        archived=call('PUT',registry+'/'+rid,200,{'operation':'archive','expected_version':2});same=commit(p,plan,200);self.assertEqual(same['target_version'],1);self.assertEqual(same['current_version'],3);self.assertEqual(same['current_status'],'archived');self.assertEqual(call('GET',registry+'/'+rid,200),archived);self.assertEqual(call('GET',root+'/'+receipt['receipt_id']+'/original',200),original)
        concurrent_a=payload('Concurrent source',tab='race');concurrent_b={**concurrent_a,'uid':str(uuid4())};pa=preview(concurrent_a);pb=preview(concurrent_b)
        with ThreadPoolExecutor(max_workers=2) as pool:
            fs=[pool.submit(commit,v,p,(200,201),headers=True) for v,p in [(concurrent_a,pa),(concurrent_b,pb)]];results=[f.result() for f in fs]
        self.assertEqual({x[2] for x in results},{200,201});self.assertEqual(results[0][0],results[1][0]);self.assertEqual(counts(),(4,3,6))
        self.assertEqual(call('GET',public+'/publications',200,who=None),public_before)
        own=call('GET',root,200);self.assertEqual({v['receipt_id'] for v in own['items']},{receipt['receipt_id'],results[0][0]['receipt_id']});self.assertTrue(all('original' not in x for x in own['items']));self.assertNotIn(foreign_receipt['receipt_id'],repr(own));self.assertNotIn(marker,Path(os.environ['LOGOS_EDITOR_TEST_LOG']).read_text(encoding='utf-8',errors='replace'))
        # Actual quota route against synthetic receipts of valid immutable versions.
        # Preflight remains dry; no additional research or receipt if byte quota is full.
        def seed(db,who,raw,tab):
            q=payload(raw,tab=tab);qid=q['uid'];qfields={**q['metadata'],'initial_intent':q['original'],'subject':'','motivation':'','overview':'','next_action':'','readiness':''};research.create(db,owners[who],{'uid':qid,**qfields});data=q['original'].encode()
            db.execute(text("""INSERT INTO research_registry_import_receipts(id,owner_uid,research_id,provider,document_key,tab_key,logical_role,source_revision,source_sha256,request_hash,original,original_size,target_version)
                VALUES(:id,:owner,:id,'local',:doc,:tab,'initial_intent','r1',:sha,:sha,:raw,:size,1)"""),{'id':qid,'owner':owners[who],'doc':marker,'tab':q['tab_key'],'sha':sha(data),'raw':data,'size':len(data)})
            return qid
        def remove_seed(ids):
            with engine.begin() as c:
                c.execute(text('DELETE FROM research_registry_import_receipts WHERE id=ANY(CAST(:ids AS uuid[]))'),{'ids':ids})
                c.execute(text('DELETE FROM research_revisions WHERE research_id=ANY(CAST(:ids AS uuid[]))'),{'ids':ids})
                c.execute(text('DELETE FROM researches WHERE id=ANY(CAST(:ids AS uuid[]))'),{'ids':ids})
        with Session(engine) as db,db.begin():
            for index in range(32):seed(db,1,'😀'*8000,'quota-'+str(index))
        before=counts();too=payload('😀'*8000,tab='over-budget');too_plan=preview(too,who=1);commit(too,too_plan,409,who=1);self.assertEqual(counts(),before);self.assertEqual(commit(foreign,fplan,200,who=1),foreign_receipt)
        first=call('GET',root,200,who=1);second=call('GET',root+'?before='+first['before'],200,who=1)
        self.assertEqual(len(first['items']),20);self.assertEqual(len(second['items']),13);self.assertIsNone(second['before']);self.assertEqual(len({x['receipt_id'] for x in first['items']+second['items']}),33)
        # Fill owner count allowance separately with tiny valid records, then
        # fill the global count and global bytes as direct synthetic quota fixtures.
        with Session(engine) as db,db.begin():
            own_count=db.scalar(text('SELECT count(*) FROM research_registry_import_receipts WHERE owner_uid=:owner'),{'owner':owners[0]});ids=[seed(db,0,'x','count-owner-'+str(i)) for i in range(MAX_OWNER_RECEIPTS-own_count)]
        too=payload('x',tab='owner-count');before=counts();commit(too,preview(too),409);self.assertEqual(counts(),before);remove_seed(ids)
        with Session(engine) as db,db.begin():
            existing=db.scalar(text('SELECT count(*) FROM research_registry_import_receipts'));ids=[seed(db,0,'x','global-count-'+str(i)) for i in range(MAX_TOTAL_RECEIPTS-existing)]
        too=payload('x',tab='global-count');before=counts();commit(too,preview(too,who=3),409,who=3);self.assertEqual(counts(),before);remove_seed(ids)
        with Session(engine) as db,db.begin():
            remaining=MAX_TOTAL_BYTES-db.scalar(text('SELECT coalesce(sum(original_size),0) FROM research_registry_import_receipts'));ids=[];index=0
            while remaining>=4:
                count=min(8000,remaining//4);ids.append(seed(db,0,'😀'*count,'global-byte-'+str(index)));index+=1;remaining-=4*count
        too=payload('😀',tab='global-byte');before=counts();commit(too,preview(too,who=3),409,who=3);self.assertEqual(counts(),before);remove_seed(ids)
        print('M13.7.1 actual owner/global count and byte quota, paginated private history PASS')
        print('M13.7.1 actual private research exact initial intent, owner/actor/CSRF, concurrent idempotent CAS, manual/archive conflict, byte quota and unchanged public PASS')
        with self.assertRaises(DBAPIError):command.downgrade(Config('alembic.ini'),'logos_0036_note_docx_receipt')
        with engine.connect() as c:self.assertEqual(c.scalars(text('SELECT version_num FROM alembic_version')).all(),[head])
        if os.environ.get('LOGOS_TEST_BACKUP_RESTORE')=='1':
            clone_name='logos_research_import_'+uuid4().hex+'_test';admin=create_engine(target.set(database='postgres'),isolation_level='AUTOCOMMIT');env={**os.environ,'PGPASSWORD':target.password or ''};args=['-h',target.host,'-p',str(target.port),'-U',target.username]
            with tempfile.TemporaryDirectory(prefix='logos-research-origin-') as tmp:
                dump=str(Path(tmp)/'fixture.dump');subprocess.run(['pg_dump',*args,'-Fc','-f',dump,target.database],env=env,check=True,timeout=60)
                with admin.connect() as c:c.exec_driver_sql('CREATE DATABASE '+clone_name)
                try:
                    subprocess.run(['pg_restore',*args,'--no-owner','--no-acl','--exit-on-error','-d',clone_name,dump],env=env,check=True,timeout=60);clone=create_engine(target.set(database=clone_name))
                    try:
                        with clone.connect() as c:
                            data=c.execute(text('SELECT original,source_sha256,target_version FROM research_registry_import_receipts WHERE id=:id'),{'id':rid}).mappings().one();self.assertEqual(bytes(data['original']),source.encode());self.assertEqual(data['source_sha256'],sha(source.encode()));self.assertEqual(data['target_version'],1)
                            current=c.execute(text('SELECT version,initial_intent,status FROM researches WHERE id=:id'),{'id':rid}).mappings().one();self.assertEqual(current['version'],3);self.assertEqual(current['initial_intent'],source);self.assertEqual(current['status'],'archived');self.assertEqual(c.scalars(text('SELECT version_num FROM alembic_version')).all(),[head])
                    finally:clone.dispose()
                finally:
                    with admin.connect() as c:c.exec_driver_sql('DROP DATABASE '+clone_name+' WITH (FORCE)')
                    admin.dispose()
            print('M13.7.1 actual pg_dump/pg_restore exact research original and manual/archive version PASS')
        cleanup();command.downgrade(Config('alembic.ini'),'logos_0036_note_docx_receipt');command.upgrade(Config('alembic.ini'),'head')
