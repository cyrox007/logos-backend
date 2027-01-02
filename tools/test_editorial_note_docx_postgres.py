"""M13.5.6 native binary DOCX note, actor-bound fixed frame and durable CAS."""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from unittest import TestCase
from urllib.error import HTTPError
from urllib.request import build_opener,HTTPSHandler,ProxyHandler,Request
from urllib.parse import urlsplit
from uuid import uuid4
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine,text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from sqlalchemy.exc import DBAPIError
from components.auth.editor_sessions import issue_after_verified_login
from components.editorial_note_import import DOCX_FRAME_MIME,DOCX_FRAME_METADATA,DOCX_FRAME_LIMIT,_frame,_reserve,MAX_OWNER_BYTES
from components.editorial_research import ResearchConflict
from components.editorial_article_docx import DOCX_MIME
from components.editorial_article_origins import digest
from tools.test_prepare_private_docx import package,png_bytes
from tools.test_prepare_private_package import zip_bytes
from tools.prepare_private_docx import Converter,read_archive
import http.client,json,os,ssl,subprocess,tempfile


def sha(raw):return sha256(raw).hexdigest()


def frame(payload,raw):
    meta=json.dumps(payload,ensure_ascii=False,separators=(',',':')).encode()
    return len(meta).to_bytes(4,'big')+meta+raw


class DocxNote(TestCase):
    def test_strict_metadata_frame(self):
        for raw in (b'',b'\0\0\0\0x',b'\xff\xff\xff\xffx',(DOCX_FRAME_METADATA+1).to_bytes(4,'big')+b'x',
                    (5).to_bytes(4,'big')+b'{}',b'\0\0\0\x01\xffx'):
            with self.assertRaises((ValueError,UnicodeError)):_frame(raw)
        dup=b'{"uid":"x","uid":"y"}'
        with self.assertRaises(ValueError):_frame(len(dup).to_bytes(4,'big')+dup+b'raw')
        with self.assertRaises(ValueError):_frame(frame({'unknown':True},b'raw'))
        with self.assertRaises(ValueError):_frame(frame({},b''))
    def test_exact_native_docx_note_atomic_history_quota_and_restore(self):
        target=make_url(os.environ['LOGOS_EDITOR_TEST_DSN']);origin=os.environ['LOGOS_EDITOR_TEST_HTTPS']
        self.assertEqual(target.host,'127.0.0.1');self.assertTrue(target.database.endswith('_test'))
        self.assertEqual((urlsplit(origin).scheme,urlsplit(origin).hostname),('https','127.0.0.1'))
        engine=create_engine(target);self.addCleanup(engine.dispose)
        scripts=ScriptDirectory.from_config(Config('alembic.ini'));head=scripts.get_current_head()
        self.assertIn('logos_0036_note_docx_receipt',[r.revision for r in scripts.walk_revisions()])
        with engine.connect() as conn:self.assertEqual(conn.scalars(text('SELECT version_num FROM alembic_version')).all(),[head])
        owners=[uuid4() for _ in range(4)];marker='note-docx-'+uuid4().hex;tokens=[]
        with Session(engine) as db,db.begin():
            for uid,role in zip(owners,['author','author','admin','corrector']):
                db.execute(text("""INSERT INTO users(uid,phone,email,password,firstname,surname,patronymic,monc,holy_orders,role,user_image,status,register_date,is_deleted)
                    VALUES(:id,:phone,:email,'fixture-only','Стенд','','',false,false,999,'fixture','offline',now(),false)"""),
                    {'id':uid,'phone':str(uid),'email':f'{uid}@example.test'})
                db.execute(text('INSERT INTO editor_grants(user_uid,editor_role) VALUES(:id,:role)'),{'id':uid,'role':role})
                tokens.append(issue_after_verified_login(db,uid))
        def cleanup():
            with engine.begin() as conn:
                args={'owners':owners}
                conn.execute(text('DELETE FROM research_note_import_receipts WHERE owner_uid=ANY(:owners)'),args)
                conn.execute(text('DELETE FROM research_note_import_origins WHERE owner_uid=ANY(:owners)'),args)
                conn.execute(text('DELETE FROM author_note_revisions WHERE note_id IN (SELECT id FROM author_notes WHERE owner_uid=ANY(:owners))'),args)
                conn.execute(text('DELETE FROM author_notes WHERE owner_uid=ANY(:owners)'),args)
                conn.execute(text('DELETE FROM users WHERE uid=ANY(:owners)'),args)
        self.addCleanup(cleanup)
        route='/api/editor/note-imports';notes='/api/editor/notes';pub='/api/public/v1/sites/logos'
        def call(method,path,expected,body=None,who=0,actor='default',raw=None,mime=None,request_origin=origin,headers_out=False):
            headers={'Origin':request_origin}
            if who is not None:
                headers['Cookie']='__Secure-logos-editor='+tokens[who]
                if actor=='default':actor=str(owners[who])
            if path.startswith('/api/editor/article-imports'):
                if actor not in ('default',None):headers['X-Logos-Import-Actor']=actor
            elif actor not in ('default',None):headers['X-Logos-Research-Actor']=actor
            if body is not None:raw=json.dumps(body).encode();mime='application/json'
            if mime:headers['Content-Type']=mime
            opener=build_opener(ProxyHandler({}),HTTPSHandler(context=ssl.create_default_context(cafile=os.environ['LOGOS_EDITOR_TEST_CERT'])))
            try:response=opener.open(Request(origin+path,method=method,data=raw,headers=headers),timeout=30)
            except HTTPError as exc:response=exc
            with response:
                data=response.read();self.assertIn(response.status,expected if isinstance(expected,tuple) else (expected,),(method,path,response.status,data[:160]))
                value=json.loads(data) if response.headers.get('Content-Type','').startswith('application/json') else data
                return (value,response.headers) if headers_out else value
        def counts():
            with engine.connect() as conn:return tuple(conn.execute(text(f'SELECT count(*) FROM {table} WHERE owner_uid=ANY(:owners)'),{'owners':owners}).scalar_one() for table in ('research_note_import_origins','research_note_import_receipts','author_notes'))
        existing=call('GET',pub+'/publications',200,who=None)
        text_payload={'uid':str(uuid4()),'provider':'local','document_key':marker,'tab_key':'legacy','logical_role':'note','source_revision':'r1',
          'format':'text','original':'Legacy fixture','source_sha256':sha(b'Legacy fixture'),'title':'','provenance_kind':'unknown','provenance_detail':''}
        plan=call('POST',route+'/preview',200,text_payload);legacy=call('POST',route+'/commit',201,{**text_payload,'preview_token':plan['preview_token']})
        before_text=call('GET',route+'/'+legacy['receipt_id']+'/original',200)
        command.downgrade(Config('alembic.ini'),'logos_0035_article_docx_origin');command.upgrade(Config('alembic.ini'),'head')
        self.assertEqual(call('GET',route+'/'+legacy['receipt_id']+'/original',200),before_text)
        parts=package(False);raw=zip_bytes(parts);canonical,manifest=Converter(read_archive(raw),'note').convert()
        def packet(binary,revision='r1',tab='native',uid=None):
            content,native=Converter(read_archive(binary),'note').convert()
            return {'uid':uid or str(uuid4()),'provider':'local','document_key':marker,'tab_key':tab,'logical_role':'note','source_revision':revision,
                'format':'docx','original_size':len(binary),'source_sha256':sha(binary),'canonical_sha256':sha(content.encode()),'conversion_sha256':digest(native),
                'title':'Синтетический DOCX','provenance_kind':'author','provenance_detail':'Private fixture'}
        def preview(p,binary,expected=200,who=0,**kw):
            return call('POST',route+'/docx-preview',expected,who=who,raw=frame(p,binary),mime=DOCX_FRAME_MIME,**kw)
        def commit(p,binary,plan,expected=201,who=0,**kw):
            return call('POST',route+'/docx-commit',expected,who=who,raw=frame({**p,'preview_token':plan['preview_token']},binary),mime=DOCX_FRAME_MIME,**kw)
        first=packet(raw);initial=counts()
        preview(first,raw,401,who=None);preview(first,raw,403,who=3);preview(first,raw,409,who=1,actor=str(owners[0]))
        preview(first,raw,422,actor=None);preview(first,raw,403,request_origin='https://invalid.test')
        call('POST',route+'/docx-preview',415,raw=raw,mime=DOCX_MIME)
        endpoint=urlsplit(origin)
        # Oversized Content-Length is rejected before body and before parser
        # budget reservation; exact 8MiB raw + 48KiB+4 frame absolute cap.
        con=http.client.HTTPSConnection(endpoint.hostname,endpoint.port,timeout=5,context=ssl.create_default_context(cafile=os.environ['LOGOS_EDITOR_TEST_CERT']))
        try:
            con.putrequest('POST',route+'/docx-preview')
            for k,v in {'Origin':origin,'Cookie':'__Secure-logos-editor='+tokens[0],'X-Logos-Research-Actor':str(owners[0]),
                        'Content-Type':DOCX_FRAME_MIME,'Content-Length':str(DOCX_FRAME_LIMIT+1)}.items():con.putheader(k,v)
            con.endheaders()
            with con.getresponse() as response:self.assertEqual(response.status,413)
        finally:con.close()
        self.assertEqual(counts(),initial)
        proposed=preview(first,raw);self.assertEqual(proposed['state'],'new');self.assertEqual(proposed['policy_version'],3)
        self.assertEqual(proposed['conversion']['html'],canonical);self.assertEqual(proposed['conversion']['conversion_sha256'],digest(manifest))
        self.assertEqual(counts(),initial)
        receipt=commit(first,raw,proposed);note_id=receipt['note_id'];self.assertEqual(receipt['target_version'],1)
        self.assertEqual(receipt['conversion']['sha256'],sha(canonical.encode()));self.assertNotIn('html',receipt['conversion'])
        self.assertNotIn('manifest',receipt['conversion']);self.assertEqual(counts(),tuple(x+1 for x in initial))
        note=call('GET',notes+'/'+note_id,200);self.assertEqual(note['content'],canonical)
        self.assertEqual(note['content_format'],'html')
        meta=call('GET',route+'/'+receipt['receipt_id']+'/original',200);self.assertIsNone(meta['original']);self.assertEqual(meta['conversion_sha256'],digest(manifest))
        binary,headers=call('GET',route+'/'+receipt['receipt_id']+'/docx-original',200,headers_out=True)
        self.assertEqual(binary,raw);self.assertEqual(headers['Content-Type'],DOCX_MIME);self.assertEqual(headers['X-Logos-Source-Sha256'],sha(raw));self.assertEqual(headers['Cache-Control'],'no-store')
        call('GET',route+'/'+receipt['receipt_id']+'/docx-original',404,who=1);call('GET',route+'/'+receipt['receipt_id']+'/docx-original',409,who=1,actor=str(owners[0]))
        # Receipt/replay is owner-scoped, no native manifest in list page.
        duplicate={**first,'uid':str(uuid4())};again=preview(duplicate,raw)
        self.assertEqual(again['state'],'already_imported');self.assertEqual(commit(duplicate,raw,again,200),receipt)
        history=call('GET',route,200);self.assertNotIn('docx_native_manifest',repr(history));self.assertNotIn('original',set().union(*(set(x) for x in history['items'])))
        self.assertNotIn(receipt['receipt_id'],repr(call('GET',route,200,who=1)))
        # Actual manual text edit takes precedence over a later source revision.
        altered=dict(parts);altered['word/document.xml']=altered['word/document.xml'].replace('Повтор','Другая редакция')
        raw2=zip_bytes(altered);later=packet(raw2,revision='r2')
        fields={k:note[k] for k in ('title','content','content_format','provenance_kind','provenance_detail','observed_at')};manual=call('PUT',notes+'/'+note_id,200,{'operation':'revise','expected_version':1,'fields':{**fields,'content':'<p>Ручная правка</p>'}})
        conflict=preview(later,raw2);self.assertEqual(conflict['state'],'target_conflict');before=counts()
        commit(later,raw2,conflict,409);self.assertEqual(counts(),before);self.assertEqual(call('GET',notes+'/'+note_id,200),manual)
        # A's 6 combined parse attempts consumed exact shared actor budget.
        _,headers=call('POST',route+'/docx-preview',429,raw=frame(first,raw),mime=DOCX_FRAME_MIME,headers_out=True);self.assertIn('Retry-After',headers)
        # Same original identity is independent by owner; an exact new source
        # revision may update an untouched note, preserving both raw receipts.
        second=packet(raw);second_plan=preview(second,raw,who=1);second_receipt=commit(second,raw,second_plan,who=1)
        revision=packet(raw2,revision='r2');revision_plan=preview(revision,raw2,who=1);self.assertEqual(revision_plan['state'],'update')
        updated=commit(revision,raw2,revision_plan,who=1);self.assertEqual(updated['note_id'],second_receipt['note_id']);self.assertEqual(updated['target_version'],2)
        self.assertEqual(call('GET',route+'/'+second_receipt['receipt_id']+'/docx-original',200,who=1),raw)
        self.assertEqual(call('GET',route+'/'+updated['receipt_id']+'/docx-original',200,who=1),raw2)
        self.assertEqual(call('GET',notes+'/'+updated['note_id']+'/history/1',200,who=1)['content'],canonical)
        # No loss of embedded media: referenced and unused image both reject.
        for native,reason in ((package(True),'image_requires_article_target'),({**parts,'word/media/unused.png':png_bytes()},'note_images_unsupported')):
            bad=zip_bytes(native);candidate=packet(raw,tab='unsupported');candidate.update(original_size=len(bad),source_sha256=sha(bad))
            before=counts();result=preview(candidate,bad,422,who=2)
            self.assertEqual((result['code'],result['reason']),('import_docx_unsupported',reason));self.assertEqual(counts(),before)
        # Global 12 native parses exhausted by note requests. The same admin
        # cannot start article DOCX parsing; one process budget is shared.
        _,headers=call('POST','/api/editor/article-imports/docx-preview',429,who=2,raw=raw,mime=DOCX_MIME,headers_out=True)
        self.assertIn('Retry-After',headers)
        self.assertEqual(call('GET',pub+'/publications',200,who=None),existing);call('GET',pub+'/note-imports/'+receipt['receipt_id'],404,who=None)
        with engine.connect() as conn:
            saved=conn.execute(text('SELECT original,docx_native_manifest,conversion_manifest FROM research_note_import_receipts WHERE id=:id'),{'id':receipt['receipt_id']}).mappings().one()
            self.assertEqual(bytes(saved['original']),raw);self.assertEqual(saved['docx_native_manifest'],manifest)
        # The existing logical-byte quota includes binary originals. Fill
        # B's remaining allowance with small synthetic text receipts, then
        # exercise the actual shared _reserve function, not mocked thresholds.
        fillers=[]
        with engine.begin() as conn:
            remaining=MAX_OWNER_BYTES-conn.scalar(text('SELECT coalesce(sum(original_size),0) FROM research_note_import_receipts WHERE owner_uid=:owner'),{'owner':owners[1]})
            seq=0
            while remaining>0:
                size=min(131072,remaining);remaining-=size;seq+=1
                # Quota-only fixture uses existing v1 foreign keys and exact raw digest.
                data=b'x'*size;rid=uuid4();fillers.append(rid)
                conn.execute(text("""INSERT INTO research_note_import_receipts(id,origin_id,owner_uid,note_id,source_revision,source_sha256,request_hash,source_format,policy_version,original,original_size,target_version)
                    VALUES(:id,:origin,:owner,:origin,:revision,:sha,:sha,'text',1,:raw,:size,1)"""),
                    {'id':rid,'origin':second_receipt['note_id'],'owner':owners[1],'revision':'quota-fixture-'+str(seq),'sha':sha(data),'raw':data,'size':size})
        with Session(engine) as db,db.begin():
            with self.assertRaises(ResearchConflict):_reserve(db,owners[1],None,len(raw))
        with engine.begin() as conn:conn.execute(text('DELETE FROM research_note_import_receipts WHERE id=ANY(:ids)'),{'ids':fillers})
        with self.assertRaises(DBAPIError):command.downgrade(Config('alembic.ini'),'logos_0035_article_docx_origin')
        with engine.connect() as conn:self.assertEqual(conn.scalar(text('SELECT version_num FROM alembic_version')),head)
        if os.environ.get('LOGOS_TEST_BACKUP_RESTORE')=='1':
            restored='logos_note_docx_'+uuid4().hex+'_test';admin=create_engine(target.set(database='postgres'),isolation_level='AUTOCOMMIT')
            env={**os.environ,'PGPASSWORD':target.password or ''};args=['-h',target.host,'-p',str(target.port),'-U',target.username]
            with tempfile.TemporaryDirectory(prefix='logos-note-docx-backup-') as tmp:
                dump=str(Path(tmp)/'fixture.dump');subprocess.run(['pg_dump',*args,'-Fc','-f',dump,target.database],env=env,check=True,timeout=60)
                with admin.connect() as conn:conn.exec_driver_sql('CREATE DATABASE '+restored)
                try:
                    subprocess.run(['pg_restore',*args,'--no-owner','--no-acl','--exit-on-error','-d',restored,dump],env=env,check=True,timeout=60)
                    clone=create_engine(target.set(database=restored))
                    try:
                        with clone.connect() as conn:
                            actual=conn.execute(text('SELECT original,docx_native_manifest,conversion_manifest FROM research_note_import_receipts WHERE id=:id'),{'id':receipt['receipt_id']}).mappings().one()
                            self.assertEqual(bytes(actual['original']),raw);self.assertEqual(actual['docx_native_manifest'],manifest)
                            self.assertEqual(actual['conversion_manifest'],saved['conversion_manifest'])
                            self.assertEqual(conn.scalar(text('SELECT version_num FROM alembic_version')),head)
                    finally:clone.dispose()
                finally:
                    with admin.connect() as conn:conn.exec_driver_sql('DROP DATABASE '+restored+' WITH (FORCE)')
                    admin.dispose()
            print('M13.5.6 actual PG backup/restore exact native note original and manifest PASS')
        self.assertNotIn(marker,Path(os.environ['LOGOS_EDITOR_TEST_LOG']).read_text(encoding='utf-8',errors='replace'))
        print('M13.5.6 actual private DOCX note exact bytes, CAS/replay/history/ACL, reject both image forms, shared rate and quota PASS')
        cleanup();command.downgrade(Config('alembic.ini'),'logos_0035_article_docx_origin');command.upgrade(Config('alembic.ini'),'head')
