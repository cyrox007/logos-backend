"""M06 real PostgreSQL + HTTPS private source/use/media isolation."""
import io,json,os,ssl,subprocess,tempfile
from pathlib import Path
from hashlib import sha256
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
from PIL import Image
from components.auth.editor_sessions import issue_after_verified_login
from components.editorial_metadata import snapshot_metadata
from components.editorial_reading_context import snapshot_context
from components.editorial_media import available_editor_images,read_editor_image,snapshot_editor_images
from components.editorial_drafts import DraftImageInvalid


class PrivateSources(TestCase):
    def test_scoped_sources_evidence_and_attachments(self):
        target=make_url(os.environ['LOGOS_EDITOR_TEST_DSN']);origin=os.environ['LOGOS_EDITOR_TEST_HTTPS']
        self.assertEqual(target.host,'127.0.0.1');self.assertTrue(target.database.endswith('_test'));self.assertEqual((urlsplit(origin).scheme,urlsplit(origin).hostname),('https','127.0.0.1'))
        engine=create_engine(target);self.addCleanup(engine.dispose)
        owners=[uuid4(),uuid4(),uuid4()];tokens=[];shared=uuid4();marker='private-source-'+uuid4().hex;source=str(uuid4());asset=str(uuid4())
        with Session(engine) as db,db.begin():
            for uid,role in zip(owners,['author','admin','corrector']):
                db.execute(text("""INSERT INTO users(uid,phone,email,password,firstname,surname,patronymic,monc,holy_orders,role,user_image,status,register_date,is_deleted) VALUES(:id,:phone,:email,'fixture-only','Тест','','',false,false,999,'fixture','offline',now(),false)"""),{'id':uid,'phone':str(uid),'email':f'{uid}@example.test'})
                db.execute(text('INSERT INTO editor_grants(user_uid,editor_role) VALUES(:uid,:role)'),{'uid':uid,'role':role});tokens.append(issue_after_verified_login(db,uid))
            db.execute(text("INSERT INTO editorial_sources(id,description,url,archive_reference,version) VALUES(:id,'Legacy public source','https://example.test/','legacy',1)"),{'id':shared})
        def cleanup():
            with engine.begin() as c:
                v={'owners':owners,'shared':shared}
                c.execute(text('DELETE FROM research_media_attachments WHERE asset_id IN (SELECT id FROM media_assets WHERE owner_uid=ANY(:owners))'),v)
                c.execute(text('DELETE FROM media_assets WHERE owner_uid=ANY(:owners)'),v)
                c.execute(text('DELETE FROM research_source_use_revisions WHERE use_id IN (SELECT u.id FROM research_source_uses u JOIN researches r ON r.id=u.research_id WHERE r.owner_uid=ANY(:owners))'),v)
                c.execute(text('DELETE FROM research_source_uses WHERE research_id IN (SELECT id FROM researches WHERE owner_uid=ANY(:owners))'),v)
                c.execute(text('DELETE FROM research_source_revisions WHERE source_id IN (SELECT id FROM editorial_sources WHERE owner_uid=ANY(:owners))'),v)
                c.execute(text('DELETE FROM research_source_details WHERE source_id IN (SELECT id FROM editorial_sources WHERE owner_uid=ANY(:owners))'),v)
                c.execute(text('DELETE FROM editorial_sources WHERE owner_uid=ANY(:owners) OR id=:shared'),v)
                c.execute(text('DELETE FROM research_revisions WHERE research_id IN (SELECT id FROM researches WHERE owner_uid=ANY(:owners))'),v)
                c.execute(text('DELETE FROM researches WHERE owner_uid=ANY(:owners)'),v)
                c.execute(text('DELETE FROM author_note_revisions WHERE note_id IN (SELECT id FROM author_notes WHERE owner_uid=ANY(:owners))'),v)
                c.execute(text('DELETE FROM author_notes WHERE owner_uid=ANY(:owners)'),v)
                c.execute(text('DELETE FROM users WHERE uid=ANY(:owners)'),v)
        self.addCleanup(cleanup)
        def call(method,path,status,body=None,account=0,actor='default',origin_header=origin,mime=None,filename=None,binary=False):
            h={'Origin':origin_header};raw=None
            if account is not None:
                h['Cookie']='__Secure-logos-editor='+tokens[account]
                if actor=='default':actor=str(owners[account])
            if actor not in ('default',None):h['X-Logos-Research-Actor']=actor
            if body is not None:
                raw=body if mime else json.dumps(body,ensure_ascii=False).encode();h['Content-Type']=mime or 'application/json'
            if filename:h['X-Logos-Filename']=filename
            opener=build_opener(ProxyHandler({}),HTTPSHandler(context=ssl.create_default_context(cafile=os.environ['LOGOS_EDITOR_TEST_CERT'])))
            try:r=opener.open(Request(origin+path,method=method,data=raw,headers=h),timeout=15)
            except HTTPError as exc:r=exc
            with r:
                raw=r.read();self.assertIn(r.status,(status,) if isinstance(status,int) else status,(method,path,r.status,raw[:200]))
                if binary:return raw,dict(r.headers)
                return json.loads(raw) if r.headers.get('Content-Type','').startswith('application/json') else raw
        base='/api/editor/research-sources';pub='/api/public/v1/sites/logos';research='/api/editor/researches'
        fields={'description':marker,'url':'https://example.test/private','archive_reference':marker,'work_title':'Fixture','edition':'First','kind':'game','provenance':marker,'rights':'private','access_note':marker}
        initial=call('GET',pub+'/publications',200,account=None)
        private=call('POST',base,201,{'uid':source,**fields});self.assertEqual(private['scope'],'research_private')
        self.assertEqual(call('POST',base,200,{'uid':source,**fields}),private)
        call('POST',base,409,{'uid':source,**{**fields,'description':'different'}})
        call('POST',base,409,{'uid':source,**fields},account=1)
        call('GET',base+'/'+source,404,account=1);call('GET',base+'/'+source,401,account=None);call('GET',base+'/'+source,409,account=1,actor=str(owners[0]))
        call('POST',base,403,{'uid':str(uuid4()),**fields},account=2)
        call('POST',base,403,{'uid':str(uuid4()),**fields},origin_header='https://invalid.test')
        self.assertNotIn(marker,json.dumps(call('GET',base,200,account=1)))
        self.assertNotIn(marker,json.dumps(call('GET','/api/editor/registry/sources',200,account=1)))
        call('PUT','/api/editor/registry/sources/'+source,409,{'description':'bad','url':'','archive_reference':'','expected_version':1},account=1)
        meta={'author_ids':[],'abstract':'','keywords':[],'source_ids':[source]}
        with Session(engine) as db:
            with self.assertRaises(ValueError):snapshot_metadata(db,meta)
            legacy=snapshot_metadata(db,{**meta,'source_ids':[str(shared)]})['bibliography'][0]
            self.assertEqual(set(legacy),{'id','description','url','archive_reference'})
        def new_research(title,account=0):
            return call('POST',research,201,{'uid':str(uuid4()),'title':title,'initial_intent':'Fixture','subject':'','motivation':'','overview':'','next_action':'','readiness':'','type_id':None,'priority':None,'status':'idea'},account=account)['id']
        a=new_research('A');a2=new_research('A2');b=new_research('B',1)
        note=call('POST','/api/editor/notes',201,{'uid':str(uuid4()),'title':'','content':marker,'content_format':'text','provenance_kind':None,'provenance_detail':'','observed_at':None})['id']
        use={'uid':str(uuid4()),'source_id':source,'source_version':1,'locator':{'type':'game','quest':'Fixture','string_id':'id42','language':'ru'},'mode':'quote','verification':'pending','verification_note':'','note_id':note}
        route=research+'/'+a+'/sources'
        first=call('POST',route,201,use);self.assertEqual(call('POST',route,200,use),first)
        call('POST',research+'/'+b+'/sources',404,{**use,'uid':str(uuid4())},account=1)
        call('POST',route,422,{**use,'uid':str(uuid4()),'locator':{'type':'scripture','book':'Бытие','chapter':1}})
        call('POST',route,422,{**use,'uid':str(uuid4()),'locator':{'type':'game','secret_field':'no'}})
        next_source=call('PUT',base+'/'+source,200,{**fields,'edition':'Second','expected_version':1});self.assertEqual(next_source['version'],2)
        self.assertEqual(call('GET',base+'/'+source+'/history/1',200),private)
        self.assertEqual(call('GET',route,200)['items'][0]['source_snapshot']['edition'],'First')
        second=call('POST',research+'/'+a2+'/sources',201,{**use,'uid':str(uuid4()),'source_version':2});self.assertEqual(second['source_snapshot']['edition'],'Second')
        change={k:use[k] for k in ('locator','mode','verification','verification_note','note_id')};change.update(verification='verified',expected_version=1)
        call('PUT',route+'/'+use['uid'],422,change)
        current=call('PUT',route+'/'+use['uid'],200,{**change,'verification_note':'Проверено вручную'});self.assertEqual(current['version'],2)
        call('PUT',route+'/'+use['uid'],409,{**change,'verification_note':'stale'})
        self.assertEqual(call('GET',route+'/'+use['uid']+'/history/1',200),first)
        # Existing shared source can be pinned without reclassifying it, and
        # exact old bibliography shape remains unchanged.
        shared_use=call('POST',route,201,{**use,'uid':str(uuid4()),'source_id':str(shared)})
        self.assertEqual(shared_use['source_snapshot']['scope'],'shared')
        img=io.BytesIO()
        with Image.new('RGB',(16,16),(55,101,12)) as image:image.save(img,format='PNG')
        data=img.getvalue();media='/api/editor/research-media';entry=media+'/note/'+note+'/'+asset
        uploaded=call('PUT',entry,200,data,mime='image/png',filename='fixture.png')
        self.assertEqual(call('PUT',entry,200,data,mime='image/png',filename='fixture.png'),uploaded)
        call('PUT',entry,409,data,mime='image/png',filename='changed.png')
        call('PUT',media+'/research/'+a+'/'+asset,409,data,mime='image/png',filename='fixture.png')
        call('GET',entry,404,account=1);call('GET',entry,401,account=None);call('GET',media+'/research/'+a+'/'+asset,404)
        call('PUT',media+'/note/'+note+'/'+str(uuid4()),404,data,account=1,mime='image/png',filename='foreign.png')
        call('PUT',media+'/note/'+note+'/'+str(uuid4()),422,b'not-png',mime='image/png',filename='invalid.png')
        actual,h=call('GET',entry,200,binary=True);self.assertEqual(sha256(actual).hexdigest(),uploaded['sha256']);self.assertEqual(h['cache-control'],'no-store');self.assertTrue(h['content-disposition'].startswith('attachment;'))
        self.assertEqual(len(call('GET',media+'/note/'+note,200)['items']),1)
        self.assertNotIn(asset,json.dumps(call('GET','/api/editor/media',200,account=1)))
        call('GET','/api/editor/media/'+asset+'/preview',404,account=1);call('GET','/api/editor/media/'+asset+'/download',404,account=1)
        self.assertEqual(call('GET','/api/editor/media/'+asset+'/usage',200,account=1),call('GET','/api/editor/media/'+str(uuid4())+'/usage',200,account=1))
        call('PUT','/api/editor/media/'+asset+'/metadata',409,{'expected_version':0,'alt_text':'bad','rights_holder':'','source_note':''},account=1)
        call('DELETE','/api/editor/media/'+asset+'/remove',409,{'expected_version':0},account=1)
        with Session(engine) as db:
            self.assertEqual(available_editor_images(db,[uuid4(),__import__('uuid').UUID(asset)]),set());self.assertIsNone(read_editor_image(db,__import__('uuid').UUID(asset)))
            with self.assertRaises(ValueError):snapshot_context(db,{'work_ids':[],'spoiler_warning':False,'scripture':[],'patristic':[],'attachments':[{'asset_id':asset,'description':'bad'}]},None,[])
            with self.assertRaises(DraftImageInvalid):snapshot_editor_images(db,uuid4(),[__import__('uuid').UUID(asset)])
        # Owner quota uses actual private bytea sizes under the existing media
        # lock. Seed synthetic bytes only to reach the quota; API never accepts
        # this invalid media as an upload. Ordinary article quota stays unchanged.
        from components.editorial_media import private_media_bytes,media_reference_guard
        with Session(engine) as db,db.begin():
            media_reference_guard(db);legacy_before=private_media_bytes(db)
            filler=b'Q'*(4*1024*1024);filler_sha=sha256(filler).hexdigest()
            for _ in range(3):
                fid=uuid4()
                db.execute(text("INSERT INTO media_assets(id,storage_key,original_name,extension,mime_type,size_bytes,sha256,is_public,private_image,scope,owner_uid) VALUES(:id,:key,'fixture','pdf','application/pdf',:size,:sha,false,:bytes,'research_private',:owner)"),{'id':fid,'key':'research/private/'+str(fid),'size':len(filler),'sha':filler_sha,'bytes':filler,'owner':owners[0]})
            remainder=4*1024*1024-uploaded['size_bytes'];raw=b'Q'*remainder;fid=uuid4()
            db.execute(text("INSERT INTO media_assets(id,storage_key,original_name,extension,mime_type,size_bytes,sha256,is_public,private_image,scope,owner_uid) VALUES(:id,:key,'fixture','pdf','application/pdf',:size,:sha,false,:bytes,'research_private',:owner)"),{'id':fid,'key':'research/private/'+str(fid),'size':len(raw),'sha':sha256(raw).hexdigest(),'bytes':raw,'owner':owners[0]})
            self.assertEqual(private_media_bytes(db),legacy_before)
        call('PUT',media+'/note/'+note+'/'+str(uuid4()),409,data,mime='image/png',filename='quota.png')
        self.assertEqual(call('PUT',entry,200,data,mime='image/png',filename='fixture.png'),uploaded)
        self.assertEqual(call('GET',pub+'/publications',200,account=None),initial)
        text_public=json.dumps(call('GET',pub+'/sources',200,account=None));self.assertNotIn(marker,text_public);self.assertNotIn(source,text_public)
        # Hosted CI has actual PG client binaries. Restore only this disposable
        # synthetic DB into another uniquely named local *_test database.
        if os.environ.get('LOGOS_TEST_BACKUP_RESTORE')=='1':
            script=ScriptDirectory.from_config(Config('alembic.ini'));head=script.get_current_head()
            self.assertIn('logos_0027_private_sources',[r.revision for r in script.iterate_revisions(head,'base')])
            with engine.connect() as c:
                expected_heads=c.scalars(text('SELECT version_num FROM alembic_version')).all()
            self.assertEqual(expected_heads,[head])
            restored='logos_sources_'+uuid4().hex+'_test'
            admin=create_engine(target.set(database='postgres'),isolation_level='AUTOCOMMIT')
            env={**os.environ,'PGPASSWORD':target.password or ''}
            args=['-h',target.host,'-p',str(target.port),'-U',target.username]
            with tempfile.TemporaryDirectory(prefix='logos-private-recovery-') as tmp:
                dump=str(Path(tmp)/'fixture.dump')
                subprocess.run(['pg_dump',*args,'-Fc','-f',dump,target.database],env=env,check=True,timeout=60)
                with admin.connect() as c:c.exec_driver_sql('CREATE DATABASE '+restored)
                try:
                    subprocess.run(['pg_restore',*args,'--no-owner','--no-acl','--exit-on-error','-d',restored,dump],env=env,check=True,timeout=60)
                    clone=create_engine(target.set(database=restored))
                    try:
                        with clone.connect() as c:
                            saved=c.execute(text("SELECT private_image,sha256,scope,owner_uid FROM media_assets WHERE id=:id"),{'id':asset}).one()
                            self.assertEqual((sha256(bytes(saved.private_image)).hexdigest(),saved.sha256,saved.scope,saved.owner_uid),(uploaded['sha256'],uploaded['sha256'],'research_private',owners[0]))
                            self.assertEqual(c.scalar(text("SELECT snapshot FROM research_source_revisions WHERE source_id=:id AND version=1"),{'id':source}),private)
                            self.assertEqual(c.scalar(text("SELECT snapshot FROM research_source_use_revisions WHERE use_id=:id AND version=1"),{'id':first['id']}),first)
                            self.assertEqual(c.scalars(text("SELECT version_num FROM alembic_version")).all(),expected_heads)
                    finally:clone.dispose()
                finally:
                    with admin.connect() as c:c.exec_driver_sql('DROP DATABASE '+restored+' WITH (FORCE)')
                    admin.dispose()
            print('M06 actual full pg_dump/pg_restore: exact private bytes and revision evidence verified')
        with self.assertRaises(DBAPIError):command.downgrade(Config('alembic.ini'),'logos_0026_methodology')
        cleanup();command.downgrade(Config('alembic.ini'),'logos_0026_methodology');command.upgrade(Config('alembic.ini'),'head')
