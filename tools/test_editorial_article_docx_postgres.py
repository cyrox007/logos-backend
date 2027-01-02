"""M13.5.4 actual bounded DOCX raw preview/stage/receipt over HTTPS+PG."""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from unittest import TestCase
from urllib.error import HTTPError
from urllib.request import build_opener,HTTPSHandler,ProxyHandler,Request
from urllib.parse import urlsplit
from uuid import uuid4,UUID
from sqlalchemy import create_engine,text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from sqlalchemy.exc import DBAPIError
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from components.auth.editor_sessions import issue_after_verified_login
from components.editorial_article_docx import DOCX_MIME,DOCX_MAX_BYTES
from components.editorial_article_origins import digest
from tools.test_prepare_private_docx import package
from tools.test_prepare_private_package import zip_bytes
from tools.prepare_private_docx import Converter,read_archive
import http.client,json,os,ssl,subprocess,tempfile


def sha(raw):return sha256(raw).hexdigest()


class DocxArticle(TestCase):
    def test_exact_private_binary_atomic_receipt_limits_and_restore(self):
        target=make_url(os.environ['LOGOS_EDITOR_TEST_DSN']);origin=os.environ['LOGOS_EDITOR_TEST_HTTPS']
        self.assertEqual(target.host,'127.0.0.1');self.assertTrue(target.database.endswith('_test'))
        self.assertEqual((urlsplit(origin).scheme,urlsplit(origin).hostname),('https','127.0.0.1'))
        engine=create_engine(target);self.addCleanup(engine.dispose)
        script=ScriptDirectory.from_config(Config('alembic.ini'));head=script.get_current_head()
        self.assertIn('logos_0035_article_docx_origin',[r.revision for r in script.iterate_revisions(head,'base')])
        owners=[uuid4() for _ in range(6)];prefix='m1354-'+uuid4().hex[:12];category=None
        with Session(engine) as db,db.begin():
            tokens=[]
            for who,role in zip(owners,['admin','admin','admin','editor','admin','admin']):
                db.execute(text("""INSERT INTO users(uid,phone,email,password,firstname,surname,patronymic,
                   monc,holy_orders,role,user_image,status,register_date,is_deleted) VALUES(:id,:phone,:email,
                   'fixture-only','Стенд','','',false,false,999,'fixture','offline',now(),false)"""),
                   {'id':who,'phone':str(who),'email':f'{who}@example.test'})
                db.execute(text('INSERT INTO editor_grants(user_uid,editor_role) VALUES(:id,:role)'),{'id':who,'role':role})
                tokens.append(issue_after_verified_login(db,who))
        def cleanup():
            with engine.begin() as conn:
                args={'owners':owners,'prefix':prefix+'-%'}
                asset_ids=conn.execute(text("SELECT CAST(image->>'asset_id' AS uuid) FROM research_article_import_origins o CROSS JOIN LATERAL jsonb_array_elements(o.image_manifest) image WHERE o.owner_uid=ANY(:owners)"),args).scalars().all()
                conn.execute(text('DELETE FROM research_article_import_origins WHERE owner_uid=ANY(:owners)'),args)
                conn.execute(text('DELETE FROM editor_article_imports WHERE owner_uid=ANY(:owners)'),args)
                conn.execute(text('DELETE FROM editor_article_import_cancellations WHERE owner_uid=ANY(:owners)'),args)
                conn.execute(text('DELETE FROM publications WHERE slug LIKE :prefix'),args)
                conn.execute(text('DELETE FROM media_assets WHERE original_name LIKE :prefix'),args)
                if asset_ids:conn.execute(text('DELETE FROM media_assets WHERE id=ANY(:ids)'),{'ids':asset_ids})
                if category:conn.execute(text('DELETE FROM categories WHERE id=:id'),{'id':UUID(category)})
                conn.execute(text('DELETE FROM users WHERE uid=ANY(:owners)'),args)
        self.addCleanup(cleanup)
        route='/api/editor/article-imports';public='/api/public/v1/sites/logos/publications/'
        def call(method,path,expected,body=None,who=0,actor='default',raw=None,mime=None,request_origin=origin,headers_out=False):
            headers={'Origin':request_origin,'Cookie':'__Secure-logos-editor='+tokens[who]}
            if path.startswith(route):
                if actor=='default':actor=str(owners[who])
                if actor is not None:headers['X-Logos-Import-Actor']=actor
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
            with engine.connect() as conn:
                args={'owners':owners,'prefix':prefix+'-%'}
                return tuple(conn.execute(text(sql),args).scalar_one() for sql in [
                    'SELECT count(*) FROM research_article_import_origins WHERE owner_uid=ANY(:owners)',
                    'SELECT count(*) FROM publications WHERE slug LIKE :prefix',
                    'SELECT count(*) FROM editor_article_imports WHERE owner_uid=ANY(:owners)',
                    'SELECT count(*) FROM editor_article_import_docx WHERE import_id IN (SELECT id FROM editor_article_imports WHERE owner_uid=ANY(:owners))',
                    'SELECT count(*) FROM editor_article_import_images WHERE import_id IN (SELECT id FROM editor_article_imports WHERE owner_uid=ANY(:owners))'])
        category=call('POST','/api/editor/categories',201,{'slug':prefix+'-rubric','title':'Fixture rubric','parent_id':None})['id']
        # Existing policy1 data must survive additive migration and ordinary
        # clean DOCX downgrade/re-upgrade without changing exact receipt bytes.
        legacy='<p>Legacy fixture</p>'
        text_packet={'uid':str(uuid4()),'slug':prefix+'-legacy','title':'Legacy fixture','category_id':category,'content':legacy,'images':[],
            'origin':{'provider':'local','document_key':prefix,'tab_key':'legacy','logical_role':'article','source_revision':'r1','format':'html','original':legacy,
                      'source_sha256':sha(legacy.encode()),'canonical_sha256':sha(legacy.encode())}}
        def origin_plan(value,who=0):return call('POST',route+'/origin-preview',200,{k:v for k,v in value.items() if k!='origin_preview_token'},who=who)
        def begin(value,who=0):
            preview=origin_plan(value,who);self.assertEqual(preview['state'],'new');value['origin_preview_token']=preview['preview_token']
            return call('POST',route,201,value,who=who)
        begin(text_packet);call('POST',route+'/'+text_packet['uid']+'/complete',200)
        before_legacy=call('GET',route+'/origins/'+text_packet['uid']+'/original',200)
        command.downgrade(Config('alembic.ini'),'logos_0034_article_import_origin');command.upgrade(Config('alembic.ini'),'head')
        self.assertEqual(call('GET',route+'/origins/'+text_packet['uid']+'/original',200),before_legacy)
        parts=package(True);raw=zip_bytes(parts);content,manifest=Converter(read_archive(raw),'publication-draft').convert()
        expected={'source_sha256':sha(raw),'original_size':len(raw),'canonical_sha256':sha(content.encode()),'conversion_sha256':digest(manifest),'canonical_html':content,'manifest':manifest}
        before=counts()
        call('POST',route+'/docx-preview',415,raw=raw,mime='application/zip')
        call('POST',route+'/docx-preview',403,raw=raw,mime=DOCX_MIME,who=3)
        call('POST',route+'/docx-preview',403,raw=raw,mime=DOCX_MIME,request_origin='https://example.test')
        call('POST',route+'/docx-preview',422,raw=raw,mime=DOCX_MIME,actor=None)
        # Withhold the large request body: frozen actor mismatch must reject
        # before consuming a parser slot, reading or writing raw bytes.
        endpoint=urlsplit(origin);blocked=http.client.HTTPSConnection(endpoint.hostname,endpoint.port,timeout=5,
            context=ssl.create_default_context(cafile=os.environ['LOGOS_EDITOR_TEST_CERT']))
        try:
            blocked.putrequest('POST',route+'/docx-preview')
            for k,v in {'Origin':origin,'Cookie':'__Secure-logos-editor='+tokens[1],'X-Logos-Import-Actor':str(owners[0]),
                        'Content-Type':DOCX_MIME,'Content-Length':'1024'}.items():blocked.putheader(k,v)
            blocked.endheaders()
            with blocked.getresponse() as response:self.assertEqual(response.status,409)
        finally:blocked.close()
        report=call('POST',route+'/docx-preview',200,raw=raw,mime=DOCX_MIME);self.assertEqual(report,expected)
        self.assertEqual(counts(),before)
        invalid=zip_bytes({**parts,'../traversal.xml':b'fixture'})
        rejected=call('POST',route+'/docx-preview',422,raw=invalid,mime=DOCX_MIME);self.assertEqual((rejected['code'],rejected['reason']),('import_docx_unsupported','unsafe_zip_path'));self.assertNotIn('traversal.xml',repr(rejected))
        self.assertEqual(counts(),before)
        def packet(key):
            rows=[{'key':item['key'],'name':Path(item['path']).name,'mime_type':item['mime'],'size_bytes':item['size'],'sha256':item['sha256']}
                  for item in report['manifest']['image_refs']]
            return {'uid':str(uuid4()),'slug':prefix+'-'+key,'title':'Синтетический DOCX','category_id':category,
                'content':content,'images':rows,'origin':{'provider':'local','document_key':'private-'+prefix,'tab_key':key,'logical_role':'article','source_revision':'r1','format':'docx',
                **{k:report[k] for k in ('original_size','source_sha256','canonical_sha256','conversion_sha256')}}}
        value=packet('native');over=deepcopy(value);over['origin']['original_size']=DOCX_MAX_BYTES+1
        call('POST',route+'/origin-preview',422,over)
        preview=origin_plan(value);self.assertEqual(preview['state'],'new');self.assertEqual(preview['policy_version'],3)
        self.assertEqual(preview['conversion_sha256'],report['conversion_sha256'])
        state=begin(value);uid=value['uid'];entry=route+'/'+uid
        self.assertEqual((state['docx_ready'],state['docx_sha256']),(False,None))
        call('PUT',entry+'/docx-original',404,raw=raw,mime=DOCX_MIME,who=1)
        for ref in report['manifest']['image_refs']:
            call('PUT',entry+'/images/'+ref['key'],200,raw=parts[ref['path']],mime=ref['mime'])
        baseline=counts();self.assertEqual(call('POST',entry+'/complete',409)['code'],'import_docx_incomplete')
        self.assertEqual(counts(),baseline)
        with self.assertRaises(DBAPIError):command.downgrade(Config('alembic.ini'),'logos_0034_article_import_origin')
        damaged=raw[:-1]+bytes([raw[-1]^1]);self.assertEqual(call('PUT',entry+'/docx-original',422,raw=damaged,mime=DOCX_MIME)['code'],'import_invalid')
        self.assertEqual(counts(),baseline)
        state=call('PUT',entry+'/docx-original',200,raw=raw,mime=DOCX_MIME)
        self.assertTrue(state['docx_ready']);self.assertEqual(state['docx_sha256'],sha(raw))
        self.assertEqual(call('PUT',entry+'/docx-original',200,raw=raw,mime=DOCX_MIME),state)
        self.assertEqual(counts(),(baseline[0],baseline[1],baseline[2],baseline[3]+1,baseline[4]))
        call('GET',route+'/origins/'+uid+'/docx-original',404)
        completed=call('POST',entry+'/complete',200)
        self.assertEqual((completed['status'],completed['version'],completed['docx_ready']),('completed',1,True))
        self.assertEqual(call('POST',entry+'/complete',200),completed)
        self.assertEqual(counts(),(baseline[0]+1,baseline[1]+1,baseline[2],baseline[3],baseline[4]))
        call('GET',public+value['slug'],404)
        meta=call('GET',route+'/origins/'+uid+'/original',200);self.assertIsNone(meta['original']);self.assertEqual(meta['conversion_sha256'],report['conversion_sha256'])
        original,headers=call('GET',route+'/origins/'+uid+'/docx-original',200,headers_out=True)
        self.assertEqual(original,raw);self.assertEqual(headers['Content-Type'],DOCX_MIME);self.assertEqual(headers['X-Logos-Source-Sha256'],sha(raw))
        self.assertEqual(headers['Cache-Control'],'no-store');self.assertIn('attachment; filename="original-',headers['Content-Disposition'])
        call('GET',route+'/origins/'+uid+'/docx-original',404,who=1);call('GET',route+'/origins/'+uid+'/docx-original',403,who=3)
        with engine.begin() as conn:
            receipt=conn.execute(text('SELECT original,conversion_manifest,image_manifest FROM research_article_import_origins WHERE publication_id=:id'),{'id':uid}).mappings().one()
            self.assertEqual(bytes(receipt['original']),raw);self.assertEqual(receipt['conversion_manifest']['manifest'],manifest)
            self.assertEqual(receipt['conversion_manifest']['conversion_sha256'],digest(manifest))
            self.assertEqual([x['sha256'] for x in receipt['image_manifest']],[sha(parts[x['path']]) for x in manifest['image_refs']])
            conn.execute(text("UPDATE editor_article_imports SET expires_at=now()-interval '1 second' WHERE id=:id"),{'id':uid})
        call('GET',entry,404)
        again=deepcopy(value);again['uid']=str(uuid4());found=origin_plan(again)
        self.assertEqual((found['state'],found['publication_id'],found['target_version']),('already_imported',uid,1))
        again['origin_preview_token']=found['preview_token'];call('POST',route,409,again)
        self.assertEqual(call('GET',route+'/origins/'+uid+'/docx-original',200),raw)
        # A self-consistent forged canonical packet cannot pass the original
        # binary recomputation, even if an administrator skips raw dry preview.
        forged=packet('forged');forged['content']+='<p>Different</p>';forged['origin']['canonical_sha256']=sha(forged['content'].encode())
        begin(forged,who=1);snapshot=counts()
        call('PUT',route+'/'+forged['uid']+'/docx-original',422,raw=raw,mime=DOCX_MIME,who=1);self.assertEqual(counts(),snapshot)
        call('POST',route+'/'+forged['uid']+'/cancel',200,who=1)
        cancelled=packet('cancelled');begin(cancelled,who=2)
        call('PUT',route+'/'+cancelled['uid']+'/docx-original',200,raw=raw,mime=DOCX_MIME,who=2)
        snapshot=counts();call('POST',route+'/'+cancelled['uid']+'/cancel',200,who=2)
        self.assertEqual(counts(),(snapshot[0],snapshot[1],snapshot[2]-1,snapshot[3]-1,snapshot[4]))
        # A declared 8MiB binary reservation counts the expected raw bytes,
        # not the (small) metadata JSON. Existing receipts cause A's owner
        # limit; three other eligible owners reserve 24MiB, so a fourth is
        # refused by the actual 32MiB global quota until one cancels.
        owner_probe=packet('owner-limit');owner_probe['origin']['original_size']=DOCX_MAX_BYTES
        owner_probe['origin_preview_token']=origin_plan(owner_probe)['preview_token']
        self.assertEqual(call('POST',route,409,owner_probe)['code'],'import_origin_quota')
        reservations=[]
        for who in (1,2,4):
            candidate=packet('global-reserve-'+str(who));candidate['origin']['original_size']=DOCX_MAX_BYTES
            begin(candidate,who=who);reservations.append((who,candidate))
        rival=packet('global-rival');rival['origin']['original_size']=DOCX_MAX_BYTES
        rival['origin_preview_token']=origin_plan(rival,who=5)['preview_token'];snapshot=counts()
        self.assertEqual(call('POST',route,409,rival,who=5)['code'],'import_origin_quota');self.assertEqual(counts(),snapshot)
        who,freed=reservations.pop();call('POST',route+'/'+freed['uid']+'/cancel',200,who=who)
        call('POST',route,201,rival,who=5);call('POST',route+'/'+rival['uid']+'/cancel',200,who=5)
        for who,candidate in reservations:call('POST',route+'/'+candidate['uid']+'/cancel',200,who=who)
        print('M13.5.4 actual DOCX expected binary bytes owner/global reservations and cancellation PASS')
        # Cross-process parser protection is deterministic: hold real
        # PostgreSQL advisory lock; no parser or write can run on a second slot.
        with engine.begin() as conn:
            conn.execute(text('SELECT pg_advisory_xact_lock(485921,1354)'))
            answer,headers=call('POST',route+'/docx-preview',429,raw=raw,mime=DOCX_MIME,headers_out=True)
            self.assertEqual(answer['code'],'import_docx_busy');self.assertIn('Retry-After',headers)
        # Six raw/parse attempts consumed for A; next body rejected by
        # per-actor bounded budget before any parser or write.
        answer,headers=call('POST',route+'/docx-preview',429,raw=raw,mime=DOCX_MIME,headers_out=True)
        self.assertIn('Retry-After',headers)
        # Content-Length over absolute limit: preflight returns 413 without
        # consuming the body (different eligible administrator).
        oversized=http.client.HTTPSConnection(endpoint.hostname,endpoint.port,timeout=5,
            context=ssl.create_default_context(cafile=os.environ['LOGOS_EDITOR_TEST_CERT']))
        try:
            oversized.putrequest('POST',route+'/docx-preview')
            for k,v in {'Origin':origin,'Cookie':'__Secure-logos-editor='+tokens[2],'X-Logos-Import-Actor':str(owners[2]),
                        'Content-Type':DOCX_MIME,'Content-Length':str(DOCX_MAX_BYTES+1)}.items():oversized.putheader(k,v)
            oversized.endheaders()
            with oversized.getresponse() as response:self.assertEqual(response.status,413)
        finally:oversized.close()
        with self.assertRaises(DBAPIError):command.downgrade(Config('alembic.ini'),'logos_0034_article_import_origin')
        with engine.connect() as conn:self.assertEqual(conn.scalar(text('SELECT version_num FROM alembic_version')),head)
        if os.environ.get('LOGOS_TEST_BACKUP_RESTORE')=='1':
            restored='logos_docx_origin_'+uuid4().hex+'_test';admin=create_engine(target.set(database='postgres'),isolation_level='AUTOCOMMIT')
            env={**os.environ,'PGPASSWORD':target.password or ''};args=['-h',target.host,'-p',str(target.port),'-U',target.username]
            with tempfile.TemporaryDirectory(prefix='logos-docx-origin-backup-') as tmp:
                dump=str(Path(tmp)/'fixture.dump');subprocess.run(['pg_dump',*args,'-Fc','-f',dump,target.database],env=env,check=True,timeout=60)
                with admin.connect() as conn:conn.exec_driver_sql('CREATE DATABASE '+restored)
                try:
                    subprocess.run(['pg_restore',*args,'--no-owner','--no-acl','--exit-on-error','-d',restored,dump],env=env,check=True,timeout=60)
                    clone=create_engine(target.set(database=restored))
                    try:
                        with clone.connect() as conn:
                            actual=conn.execute(text('SELECT original,conversion_manifest,image_manifest FROM research_article_import_origins WHERE publication_id=:id'),{'id':uid}).mappings().one()
                            self.assertEqual(bytes(actual['original']),raw);self.assertEqual(actual['conversion_manifest']['manifest'],manifest)
                            self.assertEqual(actual['image_manifest'],receipt['image_manifest'])
                            self.assertEqual(conn.scalar(text('SELECT version_num FROM alembic_version')),head)
                    finally:clone.dispose()
                finally:
                    with admin.connect() as conn:conn.exec_driver_sql('DROP DATABASE '+restored+' WITH (FORCE)')
                    admin.dispose()
            print('M13.5.4 actual PG backup/restore exact DOCX bytes + native conversion/image binding PASS')
        print('M13.5.4 actual authorized dry preview, strict native parser, pending/atomic receipt/cancel/expiry, bound actor, parser/rate/body budget PASS')
        cleanup();command.downgrade(Config('alembic.ini'),'logos_0034_article_import_origin');command.upgrade(Config('alembic.ini'),'head')
