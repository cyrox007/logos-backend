"""M09 exact private note fragment transfer using actual PostgreSQL and HTTPS."""
import json,os,ssl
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
from components.auth.editor_sessions import issue_after_verified_login

class NoteTransfer(TestCase):
    def test_exact_private_transfer(self):
        target=make_url(os.environ['LOGOS_EDITOR_TEST_DSN']);origin=os.environ['LOGOS_EDITOR_TEST_HTTPS']
        self.assertEqual(target.host,'127.0.0.1');self.assertTrue(target.database.endswith('_test'));self.assertEqual((urlsplit(origin).scheme,urlsplit(origin).hostname),('https','127.0.0.1'))
        engine=create_engine(target);self.addCleanup(engine.dispose)
        scripts=ScriptDirectory.from_config(Config('alembic.ini'))
        self.assertEqual(scripts.get_revision('logos_0029_note_transfer').down_revision,'logos_0028_research_claims')
        with engine.connect() as c:self.assertEqual(c.scalars(text('SELECT version_num FROM alembic_version')).all(),[scripts.get_current_head()])
        users=[uuid4(),uuid4(),uuid4()];tokens=[];pubid=uuid4();otherpub=uuid4();slug='transfer-'+pubid.hex
        with Session(engine) as db,db.begin():
            for uid,role in zip(users,['author','admin','author']):
                db.execute(text("""INSERT INTO users(uid,phone,email,password,firstname,surname,patronymic,monc,holy_orders,role,user_image,status,register_date,is_deleted) VALUES(:id,:phone,:email,'fixture-only','Тест','','',false,false,999,'fixture','offline',now(),false)"""),{'id':uid,'phone':str(uid),'email':f'{uid}@example.test'})
                db.execute(text("INSERT INTO editor_grants(user_uid,editor_role) VALUES(:uid,:role)"),{'uid':uid,'role':role});tokens.append(issue_after_verified_login(db,uid))
            for p,owner,name in [(pubid,users[0],slug),(otherpub,users[2],'transfer-'+otherpub.hex)]:
                db.execute(text("INSERT INTO publications(id,slug,title,content,source_type,is_published,owner_uid) VALUES(:id,:slug,'Fixture','<p>Old public</p>','article',false,:owner)"),{'id':p,'owner':owner,'slug':name})
        def cleanup():
            with engine.begin() as c:
                c.execute(text('DELETE FROM note_transfer_events WHERE publication_id=ANY(:ids)'),{'ids':[pubid,otherpub]})
                c.execute(text('DELETE FROM publication_published_revisions WHERE publication_id=ANY(:ids)'),{'ids':[pubid,otherpub]})
                c.execute(text('DELETE FROM publication_draft_revisions WHERE publication_id=ANY(:ids)'),{'ids':[pubid,otherpub]})
                c.execute(text('DELETE FROM publications WHERE id=ANY(:ids)'),{'ids':[pubid,otherpub]})
                c.execute(text('DELETE FROM author_note_revisions WHERE note_id IN (SELECT id FROM author_notes WHERE owner_uid=ANY(:ids))'),{'ids':users})
                c.execute(text('DELETE FROM author_notes WHERE owner_uid=ANY(:ids)'),{'ids':users})
                c.execute(text('DELETE FROM users WHERE uid=ANY(:ids)'),{'ids':users})
        self.addCleanup(cleanup)
        def call(method,path,status,body=None,account=0,actor='default',origin_header=origin):
            h={'Origin':origin_header};raw=None
            if account is not None:
                h['Cookie']='__Secure-logos-editor='+tokens[account]
                if actor=='default':actor=str(users[account])
            if actor not in ('default',None):h['X-Logos-Research-Actor']=actor
            if body is not None:raw=json.dumps(body,ensure_ascii=False).encode();h['Content-Type']='application/json'
            opener=build_opener(ProxyHandler({}),HTTPSHandler(context=ssl.create_default_context(cafile=os.environ['LOGOS_EDITOR_TEST_CERT'])))
            try:r=opener.open(Request(origin+path,method=method,data=raw,headers=h),timeout=15)
            except HTTPError as exc:r=exc
            with r:
                raw=r.read();self.assertEqual(r.status,status,(method,path,r.status,raw[:200]))
                if path.startswith('/api/editor/'):self.assertEqual(r.headers.get('Cache-Control'),'no-store')
                return json.loads(raw) if r.headers.get('Content-Type','').startswith('application/json') else raw
        notes='/api/editor/notes';draft='/api/editor/drafts/'+str(pubid);transfer=draft+'/note-transfer';public='/api/public/v1/sites/logos/publications/'+slug
        private='PRIVATE-'+uuid4().hex;fragment='Фрагмент 🧪 & <точно>'
        html='<p>Начало <strong>'+fragment.replace('&','&amp;').replace('<','&lt;').replace('>','&gt;')+'</strong> <a href="https://example.test/'+private+'" data-logos-citation="true">ссылка</a></p>'
        fields={'title':private,'content':html,'content_format':'html','provenance_kind':'author','provenance_detail':private,'observed_at':None}
        note=call('POST',notes,201,{'uid':str(uuid4()),**fields})
        foreign=call('POST',notes,201,{'uid':str(uuid4()),**fields},account=1)
        original=call('GET',notes+'/'+note['id']+'/history/1',200)
        call('PUT',notes+'/'+note['id'],200,{'operation':'revise','expected_version':1,'fields':{**fields,'content':'<p>Новая редакция</p>'}})
        body='<p>Параграф 1</p><p>Параграф 2</p>';version1=call('PUT',draft,200,{'expected_version':0,'title':'Fixture article','content':body})
        self.assertEqual(version1['version'],1)
        call('POST',draft+'/publish',200,{'expected_version':1,'expected_state_version':0},account=1)
        before=call('GET',public,200,account=None)
        preview=transfer+'/source?note_id='+note['id']+'&version=1'
        projected=call('GET',preview,200)['text'];self.assertNotIn(private,projected);self.assertIn(fragment,projected)
        start=projected.index(fragment);end=start+len(fragment);offset=body.index('</p>')+4
        payload={'uid':str(uuid4()),'expected_version':1,'expected_state_version':0,'note_id':note['id'],'note_version':1,'start_offset':start,'end_offset':end,'insert_offset':offset,'fragment_sha256':sha256(fragment.encode()).hexdigest()}
        call('GET',preview,404,account=1);call('GET',preview,409,account=1,actor=str(users[0]));call('GET',preview,422,actor=None)
        call('POST',transfer,401,payload,account=None);call('POST',transfer,409,payload,account=1,actor=str(users[0]));call('POST',transfer,403,payload,origin_header='https://invalid.test')
        call('POST','/api/editor/drafts/'+str(otherpub)+'/note-transfer',404,payload)
        rejected=call('POST',transfer,409,payload)
        self.assertEqual((rejected['code'],rejected['current_version'],rejected['current_state_version']),('draft_state_conflict',1,1))
        with engine.connect() as c:self.assertEqual(c.scalar(text('SELECT count(*) FROM note_transfer_events WHERE publication_id=:id'),{'id':pubid}),0)
        payload['expected_state_version']=1
        call('POST',transfer,404,{**payload,'note_id':foreign['id']});call('POST',transfer,422,{**payload,'fragment_sha256':'0'*64});call('POST',transfer,422,{**payload,'insert_offset':2})
        first=call('POST',transfer,200,payload);expected=body[:offset]+'<p>Фрагмент 🧪 &amp; &lt;точно&gt;</p>'+body[offset:]
        self.assertEqual(first['draft']['content'],expected);self.assertEqual(first['receipt']['note_version'],1)
        self.assertEqual(call('POST',transfer,200,payload),first);call('POST',transfer,409,{**payload,'end_offset':end-1})
        self.assertEqual(call('GET',public,200,account=None),before)
        self.assertEqual(call('GET',notes+'/'+note['id']+'/history/1',200),original)
        with engine.connect() as c:self.assertEqual(c.scalar(text('SELECT count(*) FROM note_transfer_events WHERE publication_id=:id'),{'id':pubid}),1)
        archived=call('POST',draft+'/lifecycle',200,{'operation':'archive','expected_version':2,'expected_state_version':1},account=1)
        self.assertEqual((archived['version'],archived['state_version'],archived['status']),(2,2,'archived'))
        after_archive=call('POST',transfer,200,payload)
        self.assertEqual(after_archive['receipt'],first['receipt']);self.assertIsNone(after_archive['draft']);self.assertEqual((after_archive['current_version'],after_archive['current_state_version'],after_archive['current_status']),(2,2,'archived'))
        conflict=call('POST',transfer,409,{**payload,'uid':str(uuid4()),'expected_version':2,'expected_state_version':2});self.assertEqual(conflict['code'],'draft_state_conflict')
        call('POST',draft+'/lifecycle',200,{'operation':'unarchive','expected_version':2,'expected_state_version':2},account=1)
        call('PUT',draft,200,{'expected_version':2,'title':'Fixture article','content':expected+'<p>Later draft</p>'})
        replay=call('POST',transfer,200,payload);self.assertEqual(replay['receipt'],first['receipt']);self.assertEqual(replay['current_version'],3);self.assertIsNone(replay['draft'])
        call('POST',transfer,409,{**payload,'uid':str(uuid4())})
        state=call('GET',draft,200)['state_version']
        call('POST',draft+'/publish',200,{'expected_version':3,'expected_state_version':state},account=1)
        after=call('GET',public,200,account=None);dump=json.dumps(after,ensure_ascii=False)
        self.assertIn('Фрагмент',dump);self.assertNotIn(private,dump);self.assertNotIn(note['id'],dump);self.assertNotIn(payload['uid'],dump)
        with self.assertRaises(DBAPIError):command.downgrade(Config('alembic.ini'),'logos_0028_research_claims')
        cleanup();command.downgrade(Config('alembic.ini'),'logos_0028_research_claims');command.upgrade(Config('alembic.ini'),'head')
