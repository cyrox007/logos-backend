"""M13.7 methodology uses same exact private typed receipt and historical direction pin."""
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
from components import editorial_research as research, editorial_methodology as methodology
from components.editorial_research_import import MAX_OWNER_RECEIPTS
from components.editorial_note_import import digest
import json,os,ssl,subprocess,tempfile


def sha(raw):return sha256(raw).hexdigest()


class MethodologyImport(TestCase):
    def test_exact_typed_method_origin_and_old_research_receipt(self):
        target=make_url(os.environ['LOGOS_EDITOR_TEST_DSN']);origin=os.environ['LOGOS_EDITOR_TEST_HTTPS'];self.assertEqual(target.host,'127.0.0.1');self.assertTrue(target.database.endswith('_test'));self.assertEqual((urlsplit(origin).scheme,urlsplit(origin).hostname),('https','127.0.0.1'))
        engine=create_engine(target);self.addCleanup(engine.dispose);cfg=Config('alembic.ini');scripts=ScriptDirectory.from_config(cfg);head=scripts.get_current_head();self.assertEqual(scripts.get_revision('logos_0038_method_import').down_revision,'logos_0037_research_import')
        owners=[uuid4(),uuid4(),uuid4()];tokens=[];marker='private-method-import-'+uuid4().hex;method_root='/api/editor/methodology-imports';research_root='/api/editor/research-imports';method_api='/api/editor/methodology/methodology';direction_api='/api/editor/methodology/direction';public='/api/public/v1/sites/logos'
        with Session(engine) as db,db.begin():
            for uid,role in zip(owners,['author','admin','corrector']):
                db.execute(text("""INSERT INTO users(uid,phone,email,password,firstname,surname,patronymic,monc,holy_orders,role,user_image,status,register_date,is_deleted) VALUES(:id,:phone,:email,'fixture-only','Fixture','','',false,false,999,'fixture','offline',now(),false)"""),{'id':uid,'phone':str(uid),'email':f'{uid}@example.invalid'})
                db.execute(text('INSERT INTO editor_grants(user_uid,editor_role) VALUES(:uid,:role)'),{'uid':uid,'role':role});tokens.append(issue_after_verified_login(db,uid))
        def cleanup_method():
            with engine.begin() as c:
                args={'owners':owners};c.execute(text("DELETE FROM research_registry_import_receipts WHERE owner_uid=ANY(:owners) AND target_kind='methodology'"),args)
                c.execute(text('DELETE FROM methodology_revisions WHERE methodology_id IN (SELECT id FROM methodologies WHERE owner_uid=ANY(:owners))'),args);c.execute(text('DELETE FROM methodologies WHERE owner_uid=ANY(:owners)'),args)
                c.execute(text('DELETE FROM research_direction_revisions WHERE direction_id IN (SELECT id FROM research_directions WHERE owner_uid=ANY(:owners))'),args);c.execute(text('DELETE FROM research_directions WHERE owner_uid=ANY(:owners)'),args)
        def cleanup():
            cleanup_method()
            with engine.begin() as c:
                args={'owners':owners};c.execute(text('DELETE FROM research_registry_import_receipts WHERE owner_uid=ANY(:owners)'),args);c.execute(text('DELETE FROM research_revisions WHERE research_id IN (SELECT id FROM researches WHERE owner_uid=ANY(:owners))'),args);c.execute(text('DELETE FROM researches WHERE owner_uid=ANY(:owners)'),args);c.execute(text('DELETE FROM users WHERE uid=ANY(:owners)'),args)
        self.addCleanup(cleanup)
        def call(method,path,expected,body=None,who=0,actor='default',request_origin=origin,headers=False):
            h={'Origin':request_origin};raw=None
            if who is not None:
                h['Cookie']='__Secure-logos-editor='+tokens[who]
                if actor=='default':actor=str(owners[who])
            if actor not in ('default',None):h['X-Logos-Research-Actor']=actor
            if body is not None:raw=json.dumps(body,ensure_ascii=False).encode();h['Content-Type']='application/json'
            opener=build_opener(ProxyHandler({}),HTTPSHandler(context=ssl.create_default_context(cafile=os.environ['LOGOS_EDITOR_TEST_CERT'])))
            try:r=opener.open(Request(origin+path,method=method,data=raw,headers=h),timeout=15)
            except HTTPError as exc:r=exc
            with r:
                data=r.read();self.assertIn(r.status,(expected,) if isinstance(expected,int) else expected,(method,r.status));value=json.loads(data) if r.headers.get('Content-Type','').startswith('application/json') else data
                return (value,r.headers,r.status) if headers else value
        def preview(p,status=200,**kw):return call('POST',method_root+'/preview',status,p,**kw)
        def commit(p,plan,status=201,**kw):return call('POST',method_root+'/commit',status,{**p,'preview_token':plan['preview_token']},**kw)
        def count():
            with engine.connect() as c:return (c.scalar(text('SELECT count(*) FROM methodologies WHERE owner_uid=ANY(:owners)'),{'owners':owners}),c.scalar(text("SELECT count(*) FROM research_registry_import_receipts WHERE owner_uid=ANY(:owners) AND target_kind='methodology'"),{'owners':owners}))
        # Actual upgrade of a pre-existing 0037 research receipt. Its exact old
        # fingerprint and immutable original must remain valid in new routes.
        command.downgrade(cfg,'logos_0037_research_import');rid=str(uuid4());old_raw='Existing initial intent\r\n'+marker;old_meta={'title':'','type_id':None,'priority':None,'status':'idea'};identity={'provider':'google_docs_export','document_key':marker,'tab_key':'old-research','logical_role':'initial_intent'};old_sha=sha(old_raw.encode());old_hash=digest({'identity':identity,'source_revision':'r1','source_sha256':old_sha,'metadata':old_meta,'format':'text','policy_version':1})
        with Session(engine) as db,db.begin():
            research.create(db,owners[0],{'uid':rid,**old_meta,'initial_intent':old_raw,'subject':'','motivation':'','overview':'','next_action':'','readiness':''})
            db.execute(text('''INSERT INTO research_registry_import_receipts(id,owner_uid,research_id,provider,document_key,tab_key,logical_role,source_revision,source_sha256,request_hash,original,original_size,target_version) VALUES(:id,:owner,:id,:provider,:document_key,:tab_key,:logical_role,'r1',:sha,:hash,:raw,:size,1)'''),{'id':rid,'owner':owners[0],**identity,'sha':old_sha,'hash':old_hash,'raw':old_raw.encode(),'size':len(old_raw.encode())})
        command.upgrade(cfg,'head')
        with engine.connect() as c:
            self.assertEqual(c.scalars(text('SELECT version_num FROM alembic_version')).all(),[head]);self.assertEqual(c.execute(text('SELECT target_kind,request_hash FROM research_registry_import_receipts WHERE id=:id'),{'id':rid}).one(),('research',old_hash))
        old_payload={'uid':rid,**identity,'source_revision':'r1','source_sha256':old_sha,'format':'text','original':old_raw,'metadata':old_meta};old_plan=call('POST',research_root+'/preview',200,old_payload);self.assertEqual(old_plan['state'],'already_imported');old_receipt=call('POST',research_root+'/commit',200,{**old_payload,'preview_token':old_plan['preview_token']});self.assertEqual(old_receipt['research_id'],rid);self.assertEqual(call('GET',research_root+'/'+rid+'/original',200)['original'],old_raw)
        public_before=call('GET',public+'/publications',200,who=None)
        direction=call('POST',direction_api,201,{'uid':str(uuid4()),'name':'Original direction','description':'Exact first direction'});did=direction['id']
        foreign_direction=call('POST',direction_api,201,{'uid':str(uuid4()),'name':'Foreign','description':'Only B'},who=1)
        metadata={'kind':'criteria','title':'Method title','checklist':['First\nline','Second'],'direction_id':did,'direction_version':1}
        def payload(raw,tab='method-tab',role='methodology',revision='r1',uid=None,**changes):return {'uid':uid or str(uuid4()),'provider':'google_docs_export','document_key':marker,'tab_key':tab,'logical_role':role,'source_revision':revision,'source_sha256':sha(raw.encode()),'format':'text','original':raw,'metadata':metadata,**changes}
        raw='  Методика\r\nТочный текст 😀 '+marker+' <script> plain </script>';p=payload(raw);plan=preview(p);self.assertEqual(plan['state'],'new');self.assertEqual(count(),(0,0));preview(p,401,who=None);preview(p,403,who=2);preview(p,409,who=1,actor=str(owners[0]));preview(p,403,request_origin='https://invalid.test')
        preview({**p,'metadata':{**metadata,'direction_id':foreign_direction['id']}},404);preview({**p,'metadata':{**metadata,'direction_version':2}},404);preview({**p,'metadata':{**metadata,'kind':'guessed'}},422);preview({**p,'metadata':{**metadata,'checklist':['']}},422);preview({**p,'source_sha256':'0'*64},422);preview(payload('a'*32769),422);commit(p,{'preview_token':'0'*64},409);self.assertEqual(count(),(0,0))
        # Preserve exact historical v1 pin even if direction renamed between preview and commit.
        call('PUT',direction_api+'/'+did,200,{'operation':'revise','expected_version':1,'fields':{'name':'Renamed direction','description':'Changed'}})
        receipt=commit(p,plan);mid=receipt['methodology_id'];self.assertEqual(mid,p['uid']);self.assertEqual(count(),(1,1));saved=call('GET',method_api+'/'+mid,200);self.assertEqual(saved['body'],raw);self.assertEqual(saved['checklist'],metadata['checklist']);self.assertEqual(saved['direction_reference']['pinned_name'],'Original direction');self.assertEqual(saved['direction_reference']['current_name'],'Renamed direction');self.assertEqual(saved['direction_reference']['pinned_version'],1)
        original,h,_=call('GET',method_root+'/'+mid+'/original',200,headers=True);self.assertEqual(original['original'],raw);self.assertIn('no-store',h['Cache-Control']);self.assertEqual(h['Cross-Origin-Resource-Policy'],'same-origin');self.assertEqual(commit(p,plan,200),receipt)
        foreign={**p,'uid':str(uuid4()),'metadata':{**metadata,'direction_id':None,'direction_version':None}};fplan=preview(foreign,who=1);f=commit(foreign,fplan,who=1);self.assertNotEqual(f['methodology_id'],mid)
        call('GET',method_root+'/'+mid,404,who=1);call('GET',method_root+'/'+mid+'/original',404,who=1);call('GET',method_root+'?before='+mid,404,who=1);call('GET',research_root+'/'+mid,404);call('GET',method_root+'/'+rid,404);call('GET',method_root+'?before='+rid,404);call('GET',research_root+'/'+mid+'/original',404)
        # One stable origin across target kinds; no duplicate private target or implicit conversion.
        wrong_kind=payload(raw,tab=identity['tab_key'],role=identity['logical_role']);wrong_plan=preview(wrong_kind);self.assertEqual(wrong_plan['state'],'origin_conflict');self.assertIsNone(wrong_plan['receipt']);commit(wrong_kind,wrong_plan,409)
        wrong_research={**old_payload,'uid':str(uuid4()),'tab_key':p['tab_key'],'logical_role':p['logical_role']};rp=call('POST',research_root+'/preview',200,wrong_research);self.assertEqual(rp['state'],'origin_conflict');self.assertIsNone(rp['receipt']);call('POST',research_root+'/commit',409,{**wrong_research,'preview_token':rp['preview_token']})
        changed={**p,'uid':str(uuid4()),'source_revision':'r2'};conflict=preview(changed);self.assertEqual(conflict['state'],'origin_conflict');commit(changed,conflict,409)
        manual_payload=payload('Manual fixture',tab='manual');manual=call('POST',method_api,201,{'uid':manual_payload['uid'],**metadata,'body':manual_payload['original']});commit(manual_payload,preview(manual_payload),409);self.assertEqual(call('GET',method_api+'/'+manual['id'],200),manual)
        edited=call('PUT',method_api+'/'+mid,200,{'operation':'revise','expected_version':1,'fields':{**metadata,'body':'Owner changed methodology'}});self.assertEqual(edited['version'],2)
        archived=call('PUT',method_api+'/'+mid,200,{'operation':'archive','expected_version':2});same=commit(p,plan,200);self.assertEqual(same['target_version'],1);self.assertEqual(same['current_version'],3);self.assertEqual(same['current_status'],'archived');self.assertEqual(call('GET',method_api+'/'+mid,200),archived);self.assertEqual(call('GET',method_root+'/'+mid+'/original',200),original)
        a=payload('Parallel method',tab='parallel');b={**a,'uid':str(uuid4())};pa=preview(a);pb=preview(b)
        with ThreadPoolExecutor(max_workers=2) as pool:results=[f.result() for f in [pool.submit(commit,v,p,(200,201),headers=True) for v,p in [(a,pa),(b,pb)]]]
        self.assertEqual({x[2] for x in results},{200,201});self.assertEqual(results[0][0],results[1][0]);self.assertEqual(count(),(4,3))
        own=call('GET',method_root,200);self.assertEqual({x['receipt_id'] for x in own['items']},{mid,results[0][0]['receipt_id']});self.assertNotIn(rid,repr(own));self.assertNotIn('original',set().union(*(set(x) for x in own['items'])));self.assertEqual(call('GET',research_root,200)['items'],[old_receipt])
        # Combined shared quota counts legacy research + methodology receipts.
        seeded=[]
        with Session(engine) as db,db.begin():
            owned=db.scalar(text('SELECT count(*) FROM research_registry_import_receipts WHERE owner_uid=:owner'),{'owner':owners[0]})
            for i in range(MAX_OWNER_RECEIPTS-owned):
                qid=str(uuid4());research.create(db,owners[0],{'uid':qid,**old_meta,'initial_intent':'x','subject':'','motivation':'','overview':'','next_action':'','readiness':''});seeded.append(qid)
                db.execute(text('''INSERT INTO research_registry_import_receipts(id,owner_uid,research_id,provider,document_key,tab_key,logical_role,source_revision,source_sha256,request_hash,original,original_size,target_version) VALUES(:id,:owner,:id,'local',:doc,:tab,'initial_intent','r1',:sha,:sha,:raw,1,1)'''),{'id':qid,'owner':owners[0],'doc':marker,'tab':'quota-'+str(i),'sha':sha(b'x'),'raw':b'x'})
        too=payload('Extra method',tab='quota-new');commit(too,preview(too),409);self.assertEqual(commit(p,plan,200),same);self.assertEqual(count(),(4,3))
        with engine.begin() as c:
            for table,column in [('research_registry_import_receipts','id'),('research_revisions','research_id'),('researches','id')]:c.execute(text(f'DELETE FROM {table} WHERE {column}=ANY(CAST(:ids AS uuid[]))'),{'ids':seeded})
        self.assertEqual(call('GET',public+'/publications',200,who=None),public_before);self.assertNotIn(marker,Path(os.environ['LOGOS_EDITOR_TEST_LOG']).read_text(encoding='utf-8',errors='replace'))
        with self.assertRaises(DBAPIError):command.downgrade(cfg,'logos_0037_research_import')
        with engine.connect() as c:self.assertEqual(c.scalars(text('SELECT version_num FROM alembic_version')).all(),[head])
        if os.environ.get('LOGOS_TEST_BACKUP_RESTORE')=='1':
            clone_name='logos_method_import_'+uuid4().hex+'_test';admin=create_engine(target.set(database='postgres'),isolation_level='AUTOCOMMIT');env={**os.environ,'PGPASSWORD':target.password or ''};args=['-h',target.host,'-p',str(target.port),'-U',target.username]
            with tempfile.TemporaryDirectory(prefix='logos-method-import-') as tmp:
                dump=str(Path(tmp)/'fixture.dump');subprocess.run(['pg_dump',*args,'-Fc','-f',dump,target.database],env=env,check=True,timeout=60)
                with admin.connect() as c:c.exec_driver_sql('CREATE DATABASE '+clone_name)
                try:
                    subprocess.run(['pg_restore',*args,'--no-owner','--no-acl','--exit-on-error','-d',clone_name,dump],env=env,check=True,timeout=60);clone=create_engine(target.set(database=clone_name))
                    try:
                        with clone.connect() as c:
                            data=c.execute(text('SELECT original,target_kind,request_hash FROM research_registry_import_receipts WHERE id=:id'),{'id':mid}).mappings().one();self.assertEqual(bytes(data['original']),raw.encode());self.assertEqual(data['target_kind'],'methodology');self.assertEqual(c.scalar(text('SELECT request_hash FROM research_registry_import_receipts WHERE id=:id'),{'id':rid}),old_hash)
                            snapshot=c.scalar(text('SELECT snapshot FROM methodology_revisions WHERE methodology_id=:id AND version=1'),{'id':mid});self.assertEqual(snapshot['body'],raw);self.assertEqual(snapshot['direction_version'],1);self.assertEqual(snapshot['checklist'],metadata['checklist']);self.assertEqual(c.scalars(text('SELECT version_num FROM alembic_version')).all(),[head])
                    finally:clone.dispose()
                finally:
                    with admin.connect() as c:c.exec_driver_sql('DROP DATABASE '+clone_name+' WITH (FORCE)')
                    admin.dispose()
            print('M13.7 methodology actual PG backup/restore exact original, checklist/historical pin, old research hash PASS')
        cleanup_method();command.downgrade(cfg,'logos_0037_research_import')
        with engine.connect() as c:self.assertEqual(c.execute(text('SELECT request_hash,original FROM research_registry_import_receipts WHERE id=:id'),{'id':rid}).one()[0],old_hash)
        command.upgrade(cfg,'head');self.assertEqual(call('POST',research_root+'/commit',200,{**old_payload,'preview_token':old_plan['preview_token']}),old_receipt)
        print('M13.7 methodology exact typed original, historical direction pin, owner/CAS/replay, cross-kind conflict, shared quota and original 0037 receipt upgrade/downgrade PASS')
