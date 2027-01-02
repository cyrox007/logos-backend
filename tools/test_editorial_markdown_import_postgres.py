"""M13.2 actual Markdown conversion and original/receipt compatibility."""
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

class MarkdownNoteImport(TestCase):
    def test_markdown_exact_conversion_and_migration(self):
        target=make_url(os.environ['LOGOS_EDITOR_TEST_DSN']);origin=os.environ['LOGOS_EDITOR_TEST_HTTPS']
        self.assertEqual(target.host,'127.0.0.1');self.assertTrue(target.database.endswith('_test'));self.assertEqual((urlsplit(origin).scheme,urlsplit(origin).hostname),('https','127.0.0.1'))
        engine=create_engine(target);self.addCleanup(engine.dispose)
        scripts=ScriptDirectory.from_config(Config('alembic.ini'))
        self.assertEqual(scripts.get_revision('logos_0028_research_claims').down_revision,'logos_ai09_external_grants')
        with engine.connect() as c:self.assertEqual(c.scalars(text('SELECT version_num FROM alembic_version')).all(),[scripts.get_current_head()])
        self.assertIn('logos_0028_research_claims',[r.revision for r in scripts.walk_revisions()])
        owners=[uuid4(),uuid4(),uuid4()];tokens=[];shared_source=uuid4();marker='origin-'+uuid4().hex
        with Session(engine) as db,db.begin():
            for uid,role in zip(owners,['author','admin','corrector']):
                db.execute(text("""INSERT INTO users(uid,phone,email,password,firstname,surname,patronymic,monc,holy_orders,role,user_image,status,register_date,is_deleted) VALUES(:id,:phone,:email,'fixture-only','Тест','','',false,false,999,'fixture','offline',now(),false)"""),{'id':uid,'phone':str(uid),'email':f'{uid}@example.test'})
                db.execute(text('INSERT INTO editor_grants(user_uid,editor_role) VALUES(:uid,:role)'),{'uid':uid,'role':role});tokens.append(issue_after_verified_login(db,uid))
            db.execute(text("INSERT INTO editorial_sources(id,description,url,archive_reference,version) VALUES(:id,'Fixture common','https://example.test/','',1)"),{'id':shared_source})
        def cleanup():
            with engine.begin() as c:
                v={'owners':owners,'source':shared_source};claims="SELECT c.id FROM research_claims c JOIN researches r ON r.id=c.research_id WHERE r.owner_uid=ANY(:owners)"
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
                c.execute(text('DELETE FROM research_note_import_receipts WHERE owner_uid=ANY(:owners)'),v)
                c.execute(text('DELETE FROM research_note_import_origins WHERE owner_uid=ANY(:owners)'),v)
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
        from hashlib import sha256
        root='/api/editor/note-imports';doc='markdown-'+uuid4().hex
        def payload(original,revision='r1',tab='main',fmt='markdown',uid=None):
            return {'uid':uid or str(uuid4()),'provider':'local','document_key':doc,'tab_key':tab,'logical_role':'notes','source_revision':revision,'source_sha256':sha256(original.encode()).hexdigest(),'format':fmt,'original':original,'title':'Синтетический Markdown','provenance_kind':'author','provenance_detail':''}
        def preview(p,status=200,**kwargs):return call('POST',root+'/preview',status,p,**kwargs)
        def commit(p,value,status=201,**kwargs):return call('POST',root+'/commit',status,{**p,'preview_token':value['preview_token']},**kwargs)
        def counts():
            with engine.connect() as c:return tuple(c.scalar(text(f'SELECT count(*) FROM {table} WHERE owner_uid=ANY(:owners)'),{'owners':owners}) for table in ('research_note_import_origins','research_note_import_receipts','author_notes'))
        # Old policy1 receipt survives real 0033 downgrade/re-upgrade and exact repeat.
        text_source=payload('Исходный TXT',tab='legacy',fmt='text');old_plan=preview(text_source);old_receipt=commit(text_source,old_plan)
        config=Config('alembic.ini');command.downgrade(config,'logos_0032_note_import_origins');command.upgrade(config,'head')
        self.assertEqual(call('GET',root+'/'+old_receipt['receipt_id'],200),old_receipt);self.assertEqual(commit(text_source,old_plan,status=200),old_receipt);self.assertNotIn('conversion',old_receipt)
        p=payload('# Chapter {#chapter}\r\n\r\nСноска [^a] и [^a]. [Перейти](#chapter) [Источник](https://example.test/a).\r\n\r\n| A | B |\r\n|---|---|\r\n| 1 | 2 |\r\n\r\n[^a]: Примечание **важное**.\r\n')
        before=counts();plan=preview(p);self.assertEqual(counts(),before);self.assertEqual(plan['state'],'new');self.assertEqual(plan['format'],'markdown');self.assertEqual(plan['policy_version'],2);converted=plan['conversion'];self.assertEqual(converted['sha256'],sha256(converted['html'].encode()).hexdigest());self.assertEqual(converted['counts']['footnote_refs'],2);self.assertEqual(converted['counts']['tables'],1);self.assertEqual(converted['heading_shift'],1)
        bad=payload('![image](https://example.test/image.png)',tab='bad');reject=preview(bad,status=422);self.assertEqual(reject['code'],'markdown_unsupported');self.assertEqual(reject['reason'],'image');self.assertNotIn('example.test',repr(reject));self.assertEqual(counts(),before)
        preview(p,status=409,account=1,actor=str(owners[0]));preview(p,status=403,account=2)
        receipt=commit(p,plan);self.assertEqual(receipt['policy_version'],2);self.assertEqual(receipt['source_format'],'markdown');self.assertEqual(receipt['conversion']['sha256'],converted['sha256']);self.assertNotIn('html',receipt['conversion']);note=call('GET',notes+'/'+receipt['note_id'],200);self.assertEqual(note['content_format'],'html');self.assertEqual(note['content'],converted['html'])
        raw=call('GET',root+'/'+receipt['receipt_id']+'/original',200);self.assertEqual(raw['original'],p['original']);self.assertEqual(raw['source_sha256'],p['source_sha256']);call('GET',root+'/'+receipt['receipt_id']+'/original',404,account=1)
        replay={**p,'uid':str(uuid4())};self.assertEqual(preview(replay)['state'],'already_imported');self.assertEqual(commit(replay,preview(replay),status=200),receipt);self.assertEqual(counts(),tuple(x+1 for x in before))
        newer=payload(p['original']+'\nДополнение.',revision='r2');newer_plan=preview(newer);self.assertEqual(newer_plan['state'],'update');current=call('GET',notes+'/'+receipt['note_id'],200);fields={k:current[k] for k in ('title','content','content_format','provenance_kind','provenance_detail','observed_at')};manual=call('PUT',notes+'/'+receipt['note_id'],200,{'operation':'revise','expected_version':1,'fields':{**fields,'content':'<p>Ручная правка</p>'}});commit(newer,newer_plan,status=409);self.assertEqual(preview(newer)['state'],'target_conflict');self.assertEqual(call('GET',notes+'/'+receipt['note_id'],200),manual)
        with self.assertRaises(DBAPIError) as exc:command.downgrade(config,'logos_0032_note_import_origins')
        self.assertIn('Cannot remove private Markdown import conversion history',str(exc.exception));self.assertEqual(call('GET',root+'/'+receipt['receipt_id']+'/original',200),raw);self.assertEqual(call('GET',pub+'/publications',200,account=None),initial)
