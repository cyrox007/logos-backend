"""M13.7 typed private source, explicit raw projection or exact receipt-only, shared origin."""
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
from components import editorial_research as research,editorial_methodology as methodology
from components.editorial_note_import import digest
from components.editorial_metadata import snapshot_metadata
from components.editorial_research_import import MAX_OWNER_RECEIPTS
import json,os,ssl,subprocess,tempfile


def sha(raw):return sha256(raw).hexdigest()


class SourceImport(TestCase):
    def test_explicit_private_source_raw_shared_receipt_and_old_kinds(self):
        target=make_url(os.environ['LOGOS_EDITOR_TEST_DSN']);origin=os.environ['LOGOS_EDITOR_TEST_HTTPS'];self.assertEqual(target.host,'127.0.0.1');self.assertTrue(target.database.endswith('_test'));self.assertEqual((urlsplit(origin).scheme,urlsplit(origin).hostname),('https','127.0.0.1'))
        engine=create_engine(target);self.addCleanup(engine.dispose);cfg=Config('alembic.ini');scripts=ScriptDirectory.from_config(cfg);head=scripts.get_current_head();self.assertEqual(scripts.get_revision('logos_0039_source_import').down_revision,'logos_0038_method_import')
        owners=[uuid4(),uuid4(),uuid4()];tokens=[];marker='private-source-import-'+uuid4().hex;root='/api/editor/source-imports';research_root='/api/editor/research-imports';method_root='/api/editor/methodology-imports';source_api='/api/editor/research-sources';pub='/api/public/v1/sites/logos';shared=str(uuid4())
        with Session(engine) as db,db.begin():
            for uid,role in zip(owners,['author','admin','corrector']):
                db.execute(text("""INSERT INTO users(uid,phone,email,password,firstname,surname,patronymic,monc,holy_orders,role,user_image,status,register_date,is_deleted) VALUES(:id,:phone,:email,'fixture-only','Fixture','','',false,false,999,'fixture','offline',now(),false)"""),{'id':uid,'phone':str(uid),'email':f'{uid}@example.invalid'})
                db.execute(text('INSERT INTO editor_grants(user_uid,editor_role) VALUES(:uid,:role)'),{'uid':uid,'role':role});tokens.append(issue_after_verified_login(db,uid))
            db.execute(text("INSERT INTO editorial_sources(id,description,url,archive_reference,version) VALUES(:id,'Shared fixture','https://example.invalid/shared','',1)"),{'id':shared})
        def cleanup_sources():
            with engine.begin() as c:
                args={'owners':owners,'shared':shared};c.execute(text("DELETE FROM research_registry_import_receipts WHERE owner_uid=ANY(:owners) AND target_kind='source'"),args)
                c.execute(text('DELETE FROM research_source_revisions WHERE source_id IN (SELECT id FROM editorial_sources WHERE owner_uid=ANY(:owners))'),args);c.execute(text('DELETE FROM research_source_details WHERE source_id IN (SELECT id FROM editorial_sources WHERE owner_uid=ANY(:owners))'),args);c.execute(text('DELETE FROM editorial_sources WHERE owner_uid=ANY(:owners) OR id=:shared'),args)
        def cleanup():
            cleanup_sources()
            with engine.begin() as c:
                args={'owners':owners};c.execute(text('DELETE FROM research_registry_import_receipts WHERE owner_uid=ANY(:owners)'),args);c.execute(text('DELETE FROM methodology_revisions WHERE methodology_id IN (SELECT id FROM methodologies WHERE owner_uid=ANY(:owners))'),args);c.execute(text('DELETE FROM methodologies WHERE owner_uid=ANY(:owners)'),args);c.execute(text('DELETE FROM research_revisions WHERE research_id IN (SELECT id FROM researches WHERE owner_uid=ANY(:owners))'),args);c.execute(text('DELETE FROM researches WHERE owner_uid=ANY(:owners)'),args);c.execute(text('DELETE FROM users WHERE uid=ANY(:owners)'),args)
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
        def preview(p,status=200,**kw):return call('POST',root+'/preview',status,p,**kw)
        def commit(p,plan,status=201,**kw):return call('POST',root+'/commit',status,{**p,'preview_token':plan['preview_token']},**kw)
        def counts():
            with engine.connect() as c:return (c.scalar(text('SELECT count(*) FROM editorial_sources WHERE owner_uid=ANY(:owners)'),{'owners':owners}),c.scalar(text("SELECT count(*) FROM research_registry_import_receipts WHERE owner_uid=ANY(:owners) AND target_kind='source'"),{'owners':owners}),c.scalar(text('SELECT count(*) FROM research_source_uses')))
        # Seed genuine prior 0038 receipts with earlier exact hash algorithm;
        # migration must preserve both kinds and return same historical IDs.
        command.downgrade(cfg,'logos_0038_method_import');old=[]
        with Session(engine) as db,db.begin():
            for kind in ('research','methodology'):
                uid=str(uuid4());raw='Prior '+kind+' '+marker;meta={'title':'','type_id':None,'priority':None,'status':'idea'} if kind=='research' else {'kind':'general','title':'Method','checklist':['First'],'direction_id':None,'direction_version':None}
                identity={'provider':'google_docs_export','document_key':marker,'tab_key':'old-'+kind,'logical_role':kind};source_sha=sha(raw.encode());request_hash=digest({'identity':identity,'source_revision':'r1','source_sha256':source_sha,'metadata':meta,'format':'text','policy_version':1,**({'target_kind':kind} if kind=='methodology' else {})})
                if kind=='research':research.create(db,owners[0],{'uid':uid,**meta,'initial_intent':raw,'subject':'','motivation':'','overview':'','next_action':'','readiness':''})
                else:methodology.create_methodology(db,owners[0],{'uid':uid,**meta,'body':raw})
                db.execute(text('''INSERT INTO research_registry_import_receipts(id,owner_uid,research_id,methodology_id,target_kind,provider,document_key,tab_key,logical_role,source_revision,source_sha256,request_hash,original,original_size,target_version) VALUES(:id,:owner,:research,:method,:kind,:provider,:document_key,:tab_key,:logical_role,'r1',:sha,:hash,:raw,:size,1)'''),{'id':uid,'owner':owners[0],'research':uid if kind=='research' else None,'method':uid if kind=='methodology' else None,'kind':kind,**identity,'sha':source_sha,'hash':request_hash,'raw':raw.encode(),'size':len(raw.encode())})
                old.append((kind,uid,request_hash,{'uid':uid,**identity,'source_revision':'r1','source_sha256':source_sha,'format':'text','original':raw,'metadata':meta}))
        command.upgrade(cfg,'head')
        for kind,uid,h,p in old:
            base=research_root if kind=='research' else method_root;plan=call('POST',base+'/preview',200,p);self.assertEqual(plan['state'],'already_imported');ack=call('POST',base+'/commit',200,{**p,'preview_token':plan['preview_token']});self.assertEqual(ack[kind+'_id'],uid)
            with engine.connect() as c:self.assertEqual(c.execute(text('SELECT request_hash,source_id,source_original_field FROM research_registry_import_receipts WHERE id=:id'),{'id':uid}).one(),(h,None,None))
        public_before=call('GET',pub+'/publications',200,who=None);sources_before=call('GET',pub+'/sources',200,who=None)
        meta={'description':'Explicit bibliographic '+marker,'url':'https://example.invalid/source?x=1','archive_reference':'Archive ref','work_title':'  Explicit work  ','edition':'Edition','kind':'game','provenance':'Author supplied','rights':'private','access_note':'Private note','original_field':'receipt-only'}
        def payload(raw,tab='source-tab',role='bibliography',revision='r1',uid=None,**changes):return {'uid':uid or str(uuid4()),'provider':'google_docs_export','document_key':marker,'tab_key':tab,'logical_role':role,'source_revision':revision,'source_sha256':sha(raw.encode()),'format':'text','original':raw,'metadata':meta,**changes}
        p=payload('  Original bibliography\r\nСохранить точно 😀 '+marker+'  ');plan=preview(p);self.assertEqual(plan['state'],'new');self.assertEqual(plan['original_field'],'receipt-only');self.assertEqual(plan['metadata_preview']['work_title'],'Explicit work');self.assertEqual(plan['metadata_preview']['provenance'],'Author supplied');start=counts();self.assertEqual(start[:2],(0,0));preview(p,401,who=None);preview(p,403,who=2);preview(p,409,who=1,actor=str(owners[0]));preview(p,403,request_origin='https://invalid.test')
        for bad in ({**p,'metadata':{**meta,'original_field':'auto'}},{**p,'metadata':{**meta,'rights':'assumed_verified'}},{**p,'metadata':{**meta,'url':'https://user:password@example.invalid/'}},{**p,'metadata':{**meta,'url':'https://@example.invalid/'}},{**p,'metadata':{**meta,'url':'file:///x'}},{**p,'metadata':{**meta,'original_field':'description'}},{**p,'source_sha256':'0'*64},{**p,'format':'html'}):preview(bad,422)
        for field in ('description','provenance','access_note'):
            selected={**meta,'original_field':field};del selected[field];preview(payload(' Trim would change ',metadata=selected),422);preview(payload('CRLF\r\nchange',metadata=selected),422)
        self.assertEqual(counts(),start);commit(p,{'preview_token':'0'*64},409);receipt=commit(p,plan);sid=receipt['source_id'];self.assertEqual(receipt['current_scope'],'research_private');self.assertEqual(receipt['original_field'],'receipt-only');self.assertEqual(counts(),(1,1,start[2]));saved=call('GET',source_api+'/'+sid,200);self.assertEqual(saved['description'],meta['description']);self.assertEqual(saved['work_title'],'Explicit work');self.assertEqual(saved['provenance'],'Author supplied');self.assertEqual(saved['rights'],'private');self.assertEqual(saved['scope'],'research_private')
        exact,h,_=call('GET',root+'/'+sid+'/original',200,headers=True);self.assertEqual(exact['original'],p['original']);self.assertEqual(exact['source_sha256'],p['source_sha256']);self.assertIn('no-store',h['Cache-Control']);self.assertEqual(h['Cross-Origin-Resource-Policy'],'same-origin');self.assertEqual(commit(p,plan,200),receipt)
        for field in ('description','provenance','access_note'):
            selected={**meta,'original_field':field};del selected[field];raw='Exact '+field+'\nsource';part=payload(raw,tab=field,metadata=selected);val=preview(part);self.assertEqual(val['metadata_preview'][field],raw);ack=commit(part,val);self.assertEqual(ack['original_field'],field);self.assertEqual(call('GET',source_api+'/'+ack['source_id'],200)[field],raw)
        call('GET',root+'/'+sid,404,who=1);call('GET',root+'/'+sid+'/original',404,who=1);call('GET',source_api+'/'+sid,404,who=1);call('GET',root+'?before='+sid,404,who=1);call('GET',root+'/'+sid,409,who=1,actor=str(owners[0]))
        f={**p,'uid':str(uuid4())};fplan=preview(f,who=1);fack=commit(f,fplan,who=1);self.assertNotEqual(fack['source_id'],sid)
        for kind,uid,h,old_p in old:
            other=payload('Different target',tab=old_p['tab_key'],role=old_p['logical_role']);other_plan=preview(other);self.assertEqual(other_plan['state'],'origin_conflict');self.assertIsNone(other_plan['receipt']);commit(other,other_plan,409);call('GET',root+'/'+uid,404)
            base=research_root if kind=='research' else method_root;call('GET',base+'/'+sid,404);cross={**old_p,'uid':str(uuid4()),'tab_key':p['tab_key'],'logical_role':p['logical_role']};cross_plan=call('POST',base+'/preview',200,cross);self.assertEqual(cross_plan['state'],'origin_conflict');self.assertIsNone(cross_plan['receipt']);call('POST',base+'/commit',409,{**cross,'preview_token':cross_plan['preview_token']})
        collision=payload('Shared id attempted',tab='shared-collision',uid=shared);commit(collision,preview(collision),409)
        manual_p=payload('Manual fixture',tab='manual');manual_fields={k:v for k,v in meta.items() if k!='original_field'};manual=call('POST',source_api,201,{'uid':manual_p['uid'],**manual_fields});commit(manual_p,preview(manual_p),409);self.assertEqual(call('GET',source_api+'/'+manual['id'],200),manual)
        changed=call('PUT',source_api+'/'+sid,200,{**manual_fields,'expected_version':1,'description':'Author revised'});self.assertEqual(changed['version'],2);old_ack=commit(p,plan,200);self.assertEqual(old_ack['target_version'],1);self.assertEqual(old_ack['current_version'],2);self.assertEqual(old_ack['current_scope'],'research_private');self.assertEqual(call('GET',source_api+'/'+sid,200),changed);self.assertEqual(call('GET',root+'/'+sid+'/original',200),exact);self.assertEqual(call('GET',source_api+'/'+sid+'/history/1',200)['description'],meta['description'])
        altered={**p,'uid':str(uuid4()),'source_revision':'r2'};conflict=preview(altered);self.assertEqual(conflict['state'],'origin_conflict');commit(altered,conflict,409)
        a=payload('Parallel source',tab='race');b={**a,'uid':str(uuid4())};pa=preview(a);pb=preview(b)
        with ThreadPoolExecutor(max_workers=2) as pool:results=[f.result() for f in [pool.submit(commit,v,p,(200,201),headers=True) for v,p in [(a,pa),(b,pb)]]]
        self.assertEqual({x[2] for x in results},{200,201});self.assertEqual(results[0][0],results[1][0]);self.assertEqual(counts(),(7,6,start[2]));own=call('GET',root,200);self.assertEqual(len(own['items']),5);self.assertNotIn(fack['source_id'],repr(own));self.assertTrue(all('original' not in x for x in own['items']))
        self.assertEqual(call('GET',pub+'/publications',200,who=None),public_before);self.assertEqual(call('GET',pub+'/sources',200,who=None),sources_before);self.assertNotIn(sid,json.dumps(call('GET','/api/editor/registry/sources',200,who=1)))
        with Session(engine) as db:
            with self.assertRaises(ValueError):snapshot_metadata(db,{'author_ids':[],'abstract':'','keywords':[],'source_ids':[sid]})
        # Combined quota still shared with both previous typed targets, and
        # does not block already committed exact replay after quota fills.
        seeded=[]
        with Session(engine) as db,db.begin():
            count=db.scalar(text('SELECT count(*) FROM research_registry_import_receipts WHERE owner_uid=:owner'),{'owner':owners[0]})
            for i in range(MAX_OWNER_RECEIPTS-count):
                qid=str(uuid4());research.create(db,owners[0],{'uid':qid,'title':'','type_id':None,'priority':None,'status':'idea','initial_intent':'x','subject':'','motivation':'','overview':'','next_action':'','readiness':''});seeded.append(qid)
                db.execute(text('''INSERT INTO research_registry_import_receipts(id,owner_uid,research_id,provider,document_key,tab_key,logical_role,source_revision,source_sha256,request_hash,original,original_size,target_version) VALUES(:id,:owner,:id,'local',:doc,:tab,'initial_intent','r1',:sha,:sha,:raw,1,1)'''),{'id':qid,'owner':owners[0],'doc':marker,'tab':'quota-'+str(i),'sha':sha(b'x'),'raw':b'x'})
        before=counts();too=payload('Over quota',tab='quota-new');commit(too,preview(too),409);self.assertEqual(commit(p,plan,200),old_ack);self.assertEqual(counts(),before)
        with engine.begin() as c:
            for table,column in [('research_registry_import_receipts','id'),('research_revisions','research_id'),('researches','id')]:c.execute(text(f'DELETE FROM {table} WHERE {column}=ANY(CAST(:ids AS uuid[]))'),{'ids':seeded})
        self.assertNotIn(marker,Path(os.environ['LOGOS_EDITOR_TEST_LOG']).read_text(encoding='utf-8',errors='replace'))
        with self.assertRaises(DBAPIError):command.downgrade(cfg,'logos_0038_method_import')
        with engine.connect() as c:self.assertEqual(c.scalars(text('SELECT version_num FROM alembic_version')).all(),[head])
        if os.environ.get('LOGOS_TEST_BACKUP_RESTORE')=='1':
            clone_name='logos_source_import_'+uuid4().hex+'_test';admin=create_engine(target.set(database='postgres'),isolation_level='AUTOCOMMIT');env={**os.environ,'PGPASSWORD':target.password or ''};args=['-h',target.host,'-p',str(target.port),'-U',target.username]
            with tempfile.TemporaryDirectory(prefix='logos-source-import-') as tmp:
                dump=str(Path(tmp)/'fixture.dump');subprocess.run(['pg_dump',*args,'-Fc','-f',dump,target.database],env=env,check=True,timeout=60)
                with admin.connect() as c:c.exec_driver_sql('CREATE DATABASE '+clone_name)
                try:
                    subprocess.run(['pg_restore',*args,'--no-owner','--no-acl','--exit-on-error','-d',clone_name,dump],env=env,check=True,timeout=60);clone=create_engine(target.set(database=clone_name))
                    try:
                        with clone.connect() as c:
                            data=c.execute(text('SELECT original,target_kind,source_original_field FROM research_registry_import_receipts WHERE id=:id'),{'id':sid}).mappings().one();self.assertEqual(bytes(data['original']),p['original'].encode());self.assertEqual(data['target_kind'],'source');self.assertEqual(data['source_original_field'],'receipt-only')
                            for k,uid,h,old_p in old:self.assertEqual(c.scalar(text('SELECT request_hash FROM research_registry_import_receipts WHERE id=:id'),{'id':uid}),h)
                            snapshot=c.scalar(text('SELECT snapshot FROM research_source_revisions WHERE source_id=:id AND version=1'),{'id':sid});self.assertEqual(snapshot['description'],meta['description']);self.assertEqual(snapshot['scope'],'research_private');self.assertEqual(c.scalars(text('SELECT version_num FROM alembic_version')).all(),[head])
                    finally:clone.dispose()
                finally:
                    with admin.connect() as c:c.exec_driver_sql('DROP DATABASE '+clone_name+' WITH (FORCE)')
                    admin.dispose()
            print('M13.7 source actual PG backup/restore exact native raw, field choice, source v1 and old typed hashes PASS')
        cleanup_sources();command.downgrade(cfg,'logos_0038_method_import')
        with engine.connect() as c:
            for k,uid,h,old_p in old:self.assertEqual(c.scalar(text('SELECT request_hash FROM research_registry_import_receipts WHERE id=:id'),{'id':uid}),h)
        command.upgrade(cfg,'head')
        print('M13.7 source actual private receipt-only or explicit no-normalization projection, actor/CAS/replay, cross-kind/shared quota, public and older typed hashes unchanged PASS')
