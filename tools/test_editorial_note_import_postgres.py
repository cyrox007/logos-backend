"""M13.1 actual private note origin/receipt persistence, preview and atomic import."""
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

class NoteImportOrigins(TestCase):
    def test_durable_origin_and_atomic_note_replay(self):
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
        root='/api/editor/note-imports';doc='doc-'+uuid4().hex
        def payload(original,revision='r1',tab='main',role='notes',provider='local',uid=None,fmt='text',**kwargs):
            return {'uid':uid or str(uuid4()),'provider':provider,'document_key':doc,'tab_key':tab,'logical_role':role,'source_revision':revision,'source_sha256':sha256(original.encode()).hexdigest(),'format':fmt,'original':original,'title':'Синтетический импорт','provenance_kind':'author','provenance_detail':'Локальный исходник',**kwargs}
        def preview(p,status=200,**kwargs):return call('POST',root+'/preview',status,p,**kwargs)
        def commit(p,value,status=201,**kwargs):return call('POST',root+'/commit',status,{**p,'preview_token':value['preview_token']},**kwargs)
        def counts():
            with engine.connect() as c:return tuple(c.scalar(text(f'SELECT count(*) FROM {table} WHERE owner_uid=ANY(:owners)'),{'owners':owners}) for table in ('research_note_import_origins','research_note_import_receipts','author_notes'))
        start=counts();source='Первая исходная запись\r\n'+marker;p=payload(source);plan=preview(p);self.assertEqual(plan['state'],'new');self.assertEqual(counts(),start)
        preview(p,status=401,account=None);preview(p,status=409,account=1,actor=str(owners[0]));preview(p,status=403,account=2);preview(p,status=403,origin_header='https://invalid.test')
        preview({**p,'source_sha256':'0'*64},status=422);preview({**p,'document_key':'https://example.test/secret'},status=422);preview(payload('<script>alert(1)</script>',fmt='html'),status=422);preview(payload('<p>x</p><img src="https://example.test/x">',fmt='html'),status=422);preview(payload('a'*131073),status=422);self.assertEqual(counts(),start)
        commit(p,{**plan,'preview_token':'0'*64},status=409);self.assertEqual(counts(),start)
        receipt=commit(p,plan);note_id=receipt['note_id'];self.assertEqual(note_id,p['uid']);self.assertEqual(receipt['target_version'],1);self.assertEqual(counts(),tuple(x+1 for x in start))
        note=call('GET',notes+'/'+note_id,200);self.assertEqual(note['content'],source);original=call('GET',root+'/'+receipt['receipt_id']+'/original',200);self.assertEqual(original['original'],source);self.assertEqual(original['source_sha256'],p['source_sha256']);self.assertEqual(original['original_size'],len(source.encode()))
        call('GET',root+'/'+receipt['receipt_id']+'/original',404,account=1);call('GET',root+'/'+receipt['receipt_id'],404,account=1);call('GET',root+'/'+receipt['receipt_id'],409,account=1,actor=str(owners[0]));call('GET',root+'/'+receipt['receipt_id'],401,account=None)
        duplicate={**p,'uid':str(uuid4())};again=preview(duplicate);self.assertEqual(again['state'],'already_imported');self.assertEqual(commit(duplicate,again,status=200),receipt);self.assertEqual(commit(p,plan,status=200),receipt)
        changed=payload(source+' другое');same_rev=preview(changed);self.assertEqual(same_rev['state'],'revision_conflict');commit(changed,same_rev,status=409);preview({**p,'source_revision':'different'},status=409);self.assertEqual(counts(),tuple(x+1 for x in start))
        html='<h2>Раздел</h2><table><tbody><tr><td>Ячейка</td></tr></tbody></table><p><a href="#fn1">Сноска</a></p><p id="fn1">Примечание</p>'
        tab=payload(html,tab='t.2',fmt='html',provider='google_docs_export');tabplan=preview(tab);self.assertEqual(tabplan['state'],'new');tabreceipt=commit(tab,tabplan);self.assertNotEqual(tabreceipt['note_id'],note_id);self.assertEqual(call('GET',notes+'/'+tabreceipt['note_id'],200)['content'],html)
        foreign=payload(source);foreign_plan=preview(foreign,account=1);self.assertEqual(foreign_plan['state'],'new');other_receipt=commit(foreign,foreign_plan,account=1);self.assertNotEqual(other_receipt['note_id'],note_id)
        second=payload('Вторая редакция '+marker,revision='r2');second_plan=preview(second);self.assertEqual(second_plan['state'],'update');self.assertEqual(second_plan['current_version'],1);second_receipt=commit(second,second_plan);self.assertEqual(second_receipt['note_id'],note_id);self.assertEqual(second_receipt['target_version'],2);self.assertEqual(call('GET',notes+'/'+note_id+'/history/1',200)['content'],source)
        old=commit(p,plan,status=200);self.assertEqual(old['target_version'],1);self.assertEqual(old['current_version'],2)
        third=payload('Третья исходная редакция',revision='r3');third_plan=preview(third);self.assertEqual(third_plan['state'],'update');current=call('GET',notes+'/'+note_id,200);fields={k:current[k] for k in ('title','content','content_format','provenance_kind','provenance_detail','observed_at')};manual=call('PUT',notes+'/'+note_id,200,{'operation':'revise','expected_version':2,'fields':{**fields,'content':'Моя ручная редакция'}})
        before=counts();commit(third,third_plan,status=409);self.assertEqual(counts(),before);conflict=preview(third);self.assertEqual(conflict['state'],'target_conflict');self.assertEqual(conflict['current_version'],3);commit(third,conflict,status=409);self.assertEqual(call('GET',notes+'/'+note_id,200),manual)
        tab_new=payload(html+'<p>Новый текст</p>',revision='r2',tab='t.2',fmt='html',provider='google_docs_export');tab_before=preview(tab_new);self.assertEqual(tab_before['state'],'update');call('PUT',notes+'/'+tabreceipt['note_id'],200,{'operation':'archive','expected_version':1});commit(tab_new,tab_before,status=409);self.assertEqual(preview(tab_new)['state'],'target_conflict');tab_old=commit(tab,tabplan,status=200);self.assertEqual(tab_old['target_version'],1);self.assertEqual(tab_old['current_status'],'archived')
        own_list=call('GET',root,200);self.assertEqual({x['receipt_id'] for x in own_list['items']},{receipt['receipt_id'],second_receipt['receipt_id'],tabreceipt['receipt_id']});self.assertNotIn(other_receipt['receipt_id'],repr(own_list));self.assertNotIn('original',set().union(*(set(x) for x in own_list['items'])));self.assertEqual(call('GET',root,200,account=1)['items'][0]['receipt_id'],other_receipt['receipt_id'])
        from concurrent.futures import ThreadPoolExecutor
        race=payload('Гонка точных запросов',tab='race');race_plan=preview(race);before=counts()
        with ThreadPoolExecutor(max_workers=2) as pool:
            one=pool.submit(commit,race,race_plan,(201,200));two=pool.submit(commit,race,race_plan,(201,200));a,b=one.result(),two.result()
        self.assertEqual(a,b);self.assertEqual(counts(),tuple(x+1 for x in before))
        original_bytes=b'fixture';small_hash=sha256(original_bytes).hexdigest()
        with engine.begin() as c:
            for i in range(31):
                c.execute(text("INSERT INTO research_note_import_receipts(id,origin_id,owner_uid,note_id,source_revision,source_sha256,request_hash,source_format,policy_version,original,original_size,target_version) VALUES(:id,:origin,:owner,:origin,:rev,:sha,:sha,'text',1,:raw,:size,1)"),{'id':uuid4(),'origin':race['uid'],'owner':owners[0],'rev':'synthetic-'+str(i),'sha':small_hash,'raw':original_bytes,'size':len(original_bytes)})
        capped=payload('Ещё одна версия',revision='new',tab='race');cap_plan=preview(capped);self.assertEqual(cap_plan['state'],'update');before=counts();commit(capped,cap_plan,status=409);self.assertEqual(counts(),before);self.assertEqual(commit(race,race_plan,status=200),a)
        list_page=call('GET',root,200);self.assertEqual(len(list_page['items']),20);self.assertTrue(list_page['before']);next_page=call('GET',root+'?before='+list_page['before'],200);self.assertFalse({x['receipt_id'] for x in list_page['items']} & {x['receipt_id'] for x in next_page['items']})
        self.assertEqual(call('GET',pub+'/publications',200,account=None),initial);call('GET',pub+'/note-imports/'+receipt['receipt_id'],404,account=None)
        with self.assertRaises(DBAPIError) as exc:command.downgrade(Config('alembic.ini'),'logos_0031_private_search')
        self.assertIn('Cannot remove private note import origins and receipts',str(exc.exception));self.assertEqual(call('GET',root+'/'+receipt['receipt_id']+'/original',200)['original'],source)
        from pathlib import Path
        self.assertNotIn(marker,Path(os.environ['LOGOS_EDITOR_TEST_LOG']).read_text(encoding='utf-8',errors='replace'))
