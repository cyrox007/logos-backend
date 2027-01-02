"""L14 real local PostgreSQL/HTTPS; explicit synthetic scheduler invocation only."""
import json
import os
import ssl
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from unittest import TestCase
from urllib.error import HTTPError
from urllib.request import build_opener, HTTPSHandler, ProxyHandler, Request
from urllib.parse import urlsplit
from uuid import uuid4, UUID
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from components.auth.editor_sessions import issue_after_verified_login
from components.editorial_drafts import create_draft, save_draft, publish_draft, read_draft, publication_lifecycle
from components.editorial_workflow import change_workflow, read_workflow, run_due_schedules, WorkflowConflict

class WorkflowContract(TestCase):
    def setUp(self):
        target=make_url(os.environ['LOGOS_EDITOR_TEST_DSN'])
        self.origin=os.environ['LOGOS_EDITOR_TEST_HTTPS']
        self.assertEqual(target.host,'127.0.0.1');self.assertTrue(target.database.endswith('_test'))
        self.assertEqual(urlsplit(self.origin).hostname,'127.0.0.1');self.assertEqual(urlsplit(self.origin).scheme,'https')
        self.engine=create_engine(target);self.addCleanup(self.engine.dispose)
        self.prefix=uuid4().hex;self.users={};self.tokens={};self.pubs=[];self.media=[]
        with Session(self.engine) as db,db.begin():
            for role in ('author','editor','chief','corrector'):
                uid=uuid4();self.users[role]=uid
                db.execute(text("""INSERT INTO users(uid,phone,email,password,firstname,surname,patronymic,
                    monc,holy_orders,role,user_image,status,register_date,is_deleted)
                    VALUES(:id,:phone,:email,'fixture-only','Учебный редактор','','',false,false,999,'fixture','offline',now(),false)"""),
                    {'id':uid,'phone':str(uid),'email':f'{uid}@example.test'})
                db.execute(text("INSERT INTO editor_grants(user_uid,editor_role) VALUES(:uid,:role)"),{'uid':uid,'role':role})
                self.tokens[role]=issue_after_verified_login(db,uid)
        self.addCleanup(self.cleanup)
        self.opener=build_opener(ProxyHandler({}),HTTPSHandler(context=ssl.create_default_context(cafile=os.environ['LOGOS_EDITOR_TEST_CERT'])))
    def cleanup(self):
        with self.engine.begin() as conn:
            conn.execute(text('DELETE FROM publication_editorial_workflow_events WHERE publication_id=ANY(:ids)'),{'ids':self.pubs})
            conn.execute(text('DELETE FROM publications WHERE id=ANY(:ids)'),{'ids':self.pubs})
            conn.execute(text('DELETE FROM media_assets WHERE id=ANY(:ids)'),{'ids':self.media})
            conn.execute(text('DELETE FROM users WHERE uid=ANY(:ids)'),{'ids':list(self.users.values())})
    def call(self,method,path,status,role=None,payload=None,origin=None):
        headers={'Origin':origin or self.origin}
        if role:headers['Cookie']='__Secure-logos-editor='+self.tokens[role]
        data=None
        if payload is not None:data=json.dumps(payload).encode();headers['Content-Type']='application/json'
        req=Request(self.origin+'/api/editor'+path,method=method,headers=headers,data=data)
        try:response=self.opener.open(req,timeout=10)
        except HTTPError as exc:response=exc
        with response:
            raw=response.read();self.assertEqual(response.status,status,(method,path,raw))
            self.assertEqual(response.headers.get('Cache-Control'),'no-store')
            self.assertTrue(all(token.encode() not in raw for token in self.tokens.values()))
            return json.loads(raw) if raw else None
    def draft(self,owner='author'):
        with Session(self.engine) as db,db.begin():
            d=create_draft(db,slug=self.prefix+'-'+uuid4().hex[:8],title='Учебная статья',owner_uid=self.users[owner])
            self.pubs.append(d.publication_id)
            return save_draft(db,d.publication_id,expected_version=0,editor_uid=self.users[owner],title='Текст',content='<p>Учебная редакция</p>')
    def payload(self,operation,d,workflow=0,**extra):
        return dict(operation=operation,expected_version=d.version,expected_state_version=d.state_version,expected_workflow_version=workflow,**extra)
    def future(self):return (datetime.now(timezone.utc)+timedelta(hours=1)).isoformat()
    def due(self,pid):
        # Only isolated fixture clock simulation; not an HTTP facility.
        with self.engine.begin() as db:db.execute(text("UPDATE publication_editorial_workflow SET scheduled_at=now()-interval '1 minute' WHERE publication_id=:pid"),{'pid':pid})
    def count_published(self,pid):
        with self.engine.connect() as db:return db.scalar(text('SELECT count(*) FROM publication_published_revisions WHERE publication_id=:pid'),{'pid':pid})
    def schedule(self,d):
        p='/drafts/'+str(d.publication_id)+'/workflow'
        self.call('POST',p,200,'author',self.payload('submit',d))
        self.call('POST',p,200,'chief',self.payload('approve',d,1))
        self.call('POST',p,200,'editor',self.payload('schedule',d,2,scheduled_at=self.future()))
        return p
    def test_https_permissions_history_and_idempotent_scheduler(self):
        d=self.draft();pid=d.publication_id;p='/drafts/'+str(pid)+'/workflow'
        self.call('GET',p,401);self.call('GET',p,403,'chief',origin='https://outside.test')
        other=self.draft('editor')
        self.call('GET','/drafts/'+str(other.publication_id)+'/workflow',404,'author')
        w=self.call('GET',p,200,'author');self.assertFalse(w['required']);self.assertEqual(w['status'],'none')
        self.call('POST',p,403,'author',self.payload('approve',d))
        self.call('POST',p,200,'author',self.payload('submit',d))
        self.call('POST',p,409,'author',self.payload('submit',d))
        self.call('POST',p,403,'editor',self.payload('approve',d,1))
        self.call('POST',p,422,'chief',self.payload('reject',d,1))
        w=self.call('POST',p,200,'chief',self.payload('reject',d,1,note='Проверить источник'));self.assertEqual(w['status'],'rejected')
        self.call('POST',p,409,'editor',self.payload('schedule',d,2,scheduled_at=self.future()))
        self.call('POST',p,200,'author',self.payload('submit',d,2))
        w=self.call('POST',p,200,'chief',self.payload('approve',d,3));self.assertEqual(w['approved_by'],str(self.users['chief']))
        self.call('POST',p,422,'editor',self.payload('schedule',d,4,scheduled_at='2024-01-01T01:00:00+03:00'))
        self.call('POST',p,200,'editor',self.payload('schedule',d,4,scheduled_at=self.future()))
        self.call('POST','/drafts/'+str(pid)+'/publish',409,'editor',{'expected_version':d.version,'expected_state_version':d.state_version})
        with Session(self.engine) as db,db.begin():self.assertEqual(run_due_schedules(db),[])
        self.due(pid)
        def run():
            with Session(self.engine) as db,db.begin():return run_due_schedules(db)
        with ThreadPoolExecutor(max_workers=2) as pool:
            result=[entry for rows in pool.map(lambda _:run(),range(2)) for entry in rows]
        self.assertEqual(result.count((pid,'published')),1)
        self.assertEqual(self.count_published(pid),1);self.assertEqual(run(),[])
        w=self.call('GET',p,200,'author');self.assertEqual(w['status'],'published')
        self.assertEqual(w['history'][0]['actor_kind'],'scheduler');self.assertIsNone(w['history'][0]['actor_uid'])
        self.assertEqual([x['action'] for x in w['history']][:6],['publish','schedule','approve','submit','reject','submit'])
        with Session(self.engine) as db:self.assertEqual(read_draft(db,pid).published_version,d.version)
    def test_stale_versions_block_and_revoked_schedule_does_not_recover(self):
        d=self.draft();pid=d.publication_id;p=self.schedule(d)
        with Session(self.engine) as db,db.begin():
            new=save_draft(db,pid,expected_version=d.version,editor_uid=self.users['author'],title='Новая',content='<p>Новые данные</p>')
        self.assertEqual(self.call('GET',p,200,'author')['status'],'stale')
        self.due(pid)
        with Session(self.engine) as db,db.begin():self.assertIn((pid,'stale'),run_due_schedules(db))
        self.assertEqual(self.count_published(pid),0)
        self.call('POST',p,409,'author',self.payload('submit',d,4))
        w=self.call('GET',p,200,'author');self.call('POST',p,200,'author',self.payload('submit',new,w['workflow_version']))
        self.call('POST',p,200,'chief',self.payload('approve',new,w['workflow_version']+1))
        self.call('POST',p,200,'editor',self.payload('schedule',new,w['workflow_version']+2,scheduled_at=self.future()))
        with self.engine.begin() as db:db.execute(text('UPDATE editor_grants SET blocked=true WHERE user_uid=:uid'),{'uid':self.users['chief']})
        self.due(pid)
        with Session(self.engine) as db,db.begin():self.assertIn((pid,'failed'),run_due_schedules(db))
        self.assertEqual(self.count_published(pid),0)
        with self.engine.begin() as db:db.execute(text('UPDATE editor_grants SET blocked=false WHERE user_uid=:uid'),{'uid':self.users['chief']})
        with Session(self.engine) as db,db.begin():self.assertEqual(run_due_schedules(db),[])
        self.assertEqual(self.call('GET',p,200,'editor')['status'],'failed')
    def test_schedule_withdrawal_and_revoked_scheduler_and_media_consent(self):
        d=self.draft();pid=d.publication_id;p=self.schedule(d)
        w=self.call('POST',p,200,'author',self.payload('withdraw',d,3))
        self.assertEqual(w['status'],'withdrawn');self.due(pid)
        with Session(self.engine) as db,db.begin():self.assertEqual(run_due_schedules(db),[])
        self.assertEqual(self.count_published(pid),0)
        self.call('POST',p,200,'author',self.payload('submit',d,4))
        self.call('POST',p,200,'chief',self.payload('approve',d,5))
        self.call('POST',p,200,'editor',self.payload('schedule',d,6,scheduled_at=self.future()))
        with self.engine.begin() as db:
            db.execute(text("UPDATE editor_grants SET editor_role='corrector' WHERE user_uid=:uid"),{'uid':self.users['editor']})
        self.due(pid)
        with Session(self.engine) as db,db.begin():self.assertIn((pid,'failed'),run_due_schedules(db))
        self.assertEqual(self.count_published(pid),0)
        from io import BytesIO
        from PIL import Image
        from components.editorial_media import prepare_editor_image,store_editor_image
        output=BytesIO();Image.new('RGB',(2,2)).save(output,format='PNG')
        with Session(self.engine) as db,db.begin():
            image=UUID(store_editor_image(db,prepare_editor_image(output.getvalue(),'image/png','Учебный снимок.png'))['id'])
            db.execute(text("UPDATE editor_grants SET editor_role='editor' WHERE user_uid=:uid"),{'uid':self.users['editor']})
            media=save_draft(db,pid,expected_version=d.version,editor_uid=self.users['editor'],title='Снимок',content=f'<p>Фото</p><img data-logos-editor-image="{image}" alt="Учебный снимок">')
        self.media=[image]
        self.call('POST',p,200,'author',self.payload('submit',media,8))
        self.call('POST',p,422,'chief',self.payload('approve',media,9))
        self.call('POST',p,200,'chief',self.payload('approve',media,9,include_images=True))
        self.call('POST',p,422,'editor',self.payload('schedule',media,10,scheduled_at=self.future()))
        self.call('POST',p,200,'editor',self.payload('schedule',media,10,scheduled_at=self.future(),include_images=True))
        self.due(pid)
        with Session(self.engine) as db,db.begin():self.assertIn((pid,'published'),run_due_schedules(db))
        with self.engine.connect() as db:
            self.assertEqual(db.scalar(text('SELECT count(*) FROM publication_image_snapshots WHERE publication_id=:pid'),{'pid':pid}),1)
            self.assertFalse(db.scalar(text('SELECT is_public FROM media_assets WHERE id=:pid'),{'pid':image}))

    def test_scheduled_cover_only_requires_explicit_media_review(self):
        from io import BytesIO
        from PIL import Image
        from components.editorial_media import prepare_editor_image,store_editor_image
        draft=self.draft();pid=draft.publication_id
        output=BytesIO();Image.new('RGB',(2,2)).save(output,format='PNG')
        with Session(self.engine) as db,db.begin():
            image=UUID(store_editor_image(db,prepare_editor_image(output.getvalue(),'image/png','Учебная обложка.png'))['id'])
            draft=save_draft(db,pid,expected_version=draft.version,editor_uid=self.users['editor'],title=draft.title,content=draft.content,cover_asset_id=image)
        self.media=[image];p='/drafts/'+str(pid)+'/workflow'
        self.call('POST',p,200,'author',self.payload('submit',draft))
        self.call('POST',p,422,'chief',self.payload('approve',draft,1))
        self.call('POST',p,200,'chief',self.payload('approve',draft,1,include_images=True))
        self.call('POST',p,422,'editor',self.payload('schedule',draft,2,scheduled_at=self.future()))
        self.call('POST',p,200,'editor',self.payload('schedule',draft,2,scheduled_at=self.future(),include_images=True))
        self.due(pid)
        with Session(self.engine) as db,db.begin():self.assertIn((pid,'published'),run_due_schedules(db))
        with self.engine.connect() as db:
            self.assertEqual(db.scalar(text('SELECT published_cover_asset_id FROM publications WHERE id=:pid'),{'pid':pid}),image)
            self.assertEqual(db.scalar(text('SELECT count(*) FROM publication_image_snapshots WHERE publication_id=:pid'),{'pid':pid}),1)

    def test_configured_review_required_and_state_guard(self):
        d=self.draft();pid=d.publication_id
        from components.site_settings import read_settings, write_settings
        with Session(self.engine) as db,db.begin():
            original = read_settings(db)
            write_settings(db, {'expected_version':original['version'],'values':{**original['values'],'editorial_review_required':True}})
        def restore_setting():
            with Session(self.engine) as db,db.begin():
                now = read_settings(db)
                write_settings(db, {'expected_version':now['version'],'values':original['values']})
        self.addCleanup(restore_setting)
        with Session(self.engine) as db,db.begin():
            with self.assertRaises(WorkflowConflict):publish_draft(db,pid,expected_version=d.version,editor_token=self.tokens['editor'])
        with Session(self.engine) as db,db.begin():
            change_workflow(db,pid,self.tokens['author'],**self.payload('submit',d))
            change_workflow(db,pid,self.tokens['chief'],**self.payload('approve',d,1))
        # Archive/unarchive changes state version even when draft bytes unchanged.
        with Session(self.engine) as db,db.begin():
            archived=publication_lifecycle(db,pid,operation='archive',expected_version=d.version,expected_state_version=d.state_version,editor_token=self.tokens['editor'])
            current=publication_lifecycle(db,pid,operation='unarchive',expected_version=d.version,expected_state_version=archived.state_version,editor_token=self.tokens['editor'])
        with Session(self.engine) as db,db.begin():
            with self.assertRaises(WorkflowConflict):publish_draft(db,pid,expected_version=current.version,expected_state_version=current.state_version,editor_token=self.tokens['editor'])
        with Session(self.engine) as db,db.begin():
            change_workflow(db,pid,self.tokens['author'],**self.payload('submit',current,2))
            change_workflow(db,pid,self.tokens['chief'],**self.payload('approve',current,3))
            result=publish_draft(db,pid,expected_version=current.version,expected_state_version=current.state_version,editor_token=self.tokens['editor'])
            self.assertEqual(result.published_version,current.version)
        self.assertEqual(self.count_published(pid),1)

    def long_draft(self, content=None):
        d=self.draft()
        with Session(self.engine) as db,db.begin():
            return save_draft(db,d.publication_id,expected_version=d.version,editor_uid=self.users['author'],title='Первичный источник',content=content if content is not None else '<p>'+' '.join(['слово']*601)+'</p>')

    def test_readability_direct_exact_version_private_and_no_rewrite(self):
        d=self.long_draft();pid=d.publication_id;p='/drafts/'+str(pid)
        self.call('GET',p+'/readability',401);self.call('GET',p+'/readability',403,'chief',origin='https://outside.test')
        other=self.draft('editor');self.call('GET','/drafts/'+str(other.publication_id)+'/readability',404,'author')
        report=self.call('GET',p+'/readability',200,'author')
        self.assertEqual((d.version,d.state_version,601,True),(report['version'],report['state_version'],report['max_visual_gap'],report['requires_review']))
        preview=self.call('GET',p+'?view=preview',200,'author');self.assertIn('data-logos-readability=',preview['html'])
        self.assertEqual(report,preview['readability'])
        payload={'expected_version':d.version,'expected_state_version':d.state_version}
        self.call('POST',p+'/publish',403,'author',{**payload,'readability_reason':'Не изменяем источник'})
        failure=self.call('POST',p+'/publish',422,'editor',payload);self.assertEqual(failure['code'],'readability_review_required')
        self.assertEqual(self.count_published(pid),0);self.assertEqual(self.call('GET',p+'/workflow',200,'chief')['history'],[])
        self.call('POST',p+'/publish',409,'editor',{**payload,'expected_version':d.version-1,'readability_reason':'Устаревший текст'})
        approved=self.call('POST',p+'/publish',200,'editor',{**payload,'readability_reason':'Сохраняем неизменный первоисточник'})
        history=self.call('GET',p+'/workflow',200,'chief')['history']
        self.assertEqual([x['action'] for x in history],['publish','readability_ack_v1'])
        self.assertEqual((history[1]['actor_uid'],history[1]['draft_version'],history[1]['state_version'],history[1]['note']),(str(self.users['editor']),d.version,d.state_version,'Сохраняем неизменный первоисточник'))
        with Session(self.engine) as db:
            self.assertEqual(read_draft(db,pid).content,d.content)
            slug=db.scalar(text('SELECT slug FROM publications WHERE id=:pid'),{'pid':pid})
        with self.opener.open(self.origin+'/api/public/v1/sites/logos/publications/'+slug,timeout=10) as public:
            raw=public.read();self.assertEqual(public.status,200);self.assertNotIn(b'data-logos-readability',raw);self.assertNotIn(b'readability_reason',raw);self.assertNotIn('Сохраняем неизменный первоисточник'.encode(),raw)
        # Already-published version is idempotent. Withdraw changes state and
        # does not carry the old exception to a new publication action.
        self.call('POST',p+'/publish',200,'editor',{'expected_version':d.version,'expected_state_version':approved['state_version']})
        withdrawn=self.call('POST',p+'/lifecycle',200,'editor',{'operation':'withdraw','expected_version':d.version,'expected_state_version':approved['state_version']})
        self.call('POST',p+'/publish',422,'editor',{'expected_version':d.version,'expected_state_version':withdrawn['state_version']})

    def test_readability_review_schedule_ack_and_revocation(self):
        d=self.long_draft();pid=d.publication_id;p='/drafts/'+str(pid)+'/workflow'
        self.call('POST',p,200,'author',self.payload('submit',d))
        rejected=self.call('POST',p,422,'chief',self.payload('approve',d,1,note='Обычная заметка не является подтверждением'))
        self.assertEqual(rejected['code'],'readability_review_required')
        self.call('POST',p,403,'editor',self.payload('approve',d,1,readability_reason='Недостаточно прав'))
        reviewed=self.call('POST',p,200,'chief',self.payload('approve',d,1,note='Обзор проверен',readability_reason='Первоисточник без переписывания'))
        self.assertTrue(reviewed['readability_reviewed']);self.assertEqual(reviewed['workflow_version'],3)
        self.assertEqual([x['action'] for x in reviewed['history']][:3],['approve','readability_ack_v1','submit'])
        scheduled=self.call('POST',p,200,'editor',self.payload('schedule',d,3,scheduled_at=self.future()));self.assertTrue(scheduled['readability_reviewed'])
        self.due(pid)
        with Session(self.engine) as db,db.begin():self.assertIn((pid,'published'),run_due_schedules(db))
        self.assertEqual(self.count_published(pid),1)
        d=self.long_draft();pid=d.publication_id;p='/drafts/'+str(pid)+'/workflow'
        self.call('POST',p,200,'author',self.payload('submit',d));self.call('POST',p,200,'chief',self.payload('approve',d,1,readability_reason='Проверено'));self.call('POST',p,200,'editor',self.payload('schedule',d,3,scheduled_at=self.future()))
        with self.engine.begin() as db:db.execute(text('UPDATE editor_grants SET blocked=true WHERE user_uid=:uid'),{'uid':self.users['chief']})
        self.due(pid)
        with Session(self.engine) as db,db.begin():self.assertIn((pid,'failed'),run_due_schedules(db))
        self.assertEqual(self.count_published(pid),0)

    def test_readability_previous_schedule_not_implicit_ack_and_stale_version(self):
        d=self.long_draft();pid=d.publication_id;p='/drafts/'+str(pid)+'/workflow'
        self.call('POST',p,200,'author',self.payload('submit',d));self.call('POST',p,200,'chief',self.payload('approve',d,1,readability_reason='Прежняя редакция'))
        with Session(self.engine) as db,db.begin():
            new=save_draft(db,pid,expected_version=d.version,editor_uid=self.users['author'],title='Новая редакция',content=d.content+'<p>Дополнение</p>')
        self.assertFalse(self.call('GET',p,200,'chief')['readability_reviewed'])
        self.call('POST',p,409,'editor',self.payload('schedule',d,3,scheduled_at=self.future()))
        self.call('POST',p,409,'editor',self.payload('schedule',new,3,scheduled_at=self.future()))
        self.call('POST','/drafts/'+str(pid)+'/publish',422,'editor',{'expected_version':new.version,'expected_state_version':new.state_version})
        # Simulate a pre-feature schedule for the current long text. No event
        # with the server-only acknowledgement action exists for this version.
        legacy=self.draft();self.schedule(legacy);legacy_pid=legacy.publication_id
        with self.engine.begin() as db:
            db.execute(text('UPDATE publication_draft_revisions SET content=:content WHERE publication_id=:pid AND version=:v'),{'pid':legacy_pid,'v':legacy.version,'content':d.content})
        self.due(legacy_pid)
        with Session(self.engine) as db,db.begin():self.assertIn((legacy_pid,'failed'),run_due_schedules(db))
        self.assertEqual(self.count_published(legacy_pid),0)

    def test_readability_imported_notes_and_parallel_publication_gates(self):
        from pathlib import Path
        from tools.parallel_lane_fixture import full_scale_parallel
        fixture=Path(__file__).parent/'fixtures'/'readability'
        md=(fixture/'markdown.html').read_text(encoding='utf-8')
        docx=(fixture/'docx.html').read_text(encoding='utf-8')
        prose='<p>'+' '.join(['слово']*310)+'</p>'
        figure=full_scale_parallel().split('</figure>',1)[0]+'</figure>'
        for source,expect_words,visuals in ((md,490,0),(prose+figure+prose,620,1)):
            d=self.long_draft(source);p='/drafts/'+str(d.publication_id)
            metrics=self.call('GET',p+'/readability',200,'author')
            self.assertEqual((expect_words,visuals,False),(metrics['prose_words'],metrics['visuals'],metrics['requires_review']))
            preview=self.call('GET',p+'?view=preview',200,'author')
            self.assertEqual(preview['readability'],metrics)
            self.call('POST',p+'/publish',200,'editor',{'expected_version':d.version,'expected_state_version':d.state_version})
            self.assertEqual(self.count_published(d.publication_id),1)
            with Session(self.engine) as db:self.assertEqual(read_draft(db,d.publication_id).content,source)
        # Native DOCX note references remain non-blocking through exact approval,
        # schedule and the existing explicit due-job authorization path.
        d=self.long_draft(docx);p='/drafts/'+str(d.publication_id)+'/workflow'
        report=self.call('GET',p.removesuffix('/workflow')+'/readability',200,'author')
        self.assertEqual((490,False),(report['prose_words'],report['requires_review']))
        self.call('POST',p,200,'author',self.payload('submit',d))
        self.call('POST',p,200,'chief',self.payload('approve',d,1))
        self.call('POST',p,200,'editor',self.payload('schedule',d,2,scheduled_at=self.future()))
        self.due(d.publication_id)
        with Session(self.engine) as db,db.begin():self.assertIn((d.publication_id,'published'),run_due_schedules(db))
        self.assertEqual(self.count_published(d.publication_id),1)
        # Invalid dependency/reference never earns credit; no automatic bypass
        # on publication or approval, no change to the saved working content.
        for source in (md.replace('<a href="#md-ref-2">↩</a>',''),prose+figure.replace('flow-lane"','invalid"',1)+prose):
            d=self.long_draft(source);p='/drafts/'+str(d.publication_id)
            report=self.call('GET',p+'/readability',200,'author')
            self.assertTrue(report['requires_review']);self.assertGreater(report['max_visual_gap'],600)
            failure=self.call('POST',p+'/publish',422,'editor',{'expected_version':d.version,'expected_state_version':d.state_version})
            self.assertEqual(failure['code'],'readability_review_required')
            self.call('POST',p+'/workflow',200,'author',self.payload('submit',d))
            self.call('POST',p+'/workflow',422,'chief',self.payload('approve',d,1))
            self.assertEqual(self.count_published(d.publication_id),0)
