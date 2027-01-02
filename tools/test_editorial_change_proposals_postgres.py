"""M10 durable private proposals using actual PostgreSQL and HTTPS."""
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

class ChangeProposals(TestCase):
    def test_durable_conflict_and_explicit_decision(self):
        target=make_url(os.environ['LOGOS_EDITOR_TEST_DSN']);origin=os.environ['LOGOS_EDITOR_TEST_HTTPS']
        self.assertEqual(target.host,'127.0.0.1');self.assertTrue(target.database.endswith('_test'));self.assertEqual((urlsplit(origin).scheme,urlsplit(origin).hostname),('https','127.0.0.1'))
        engine=create_engine(target);self.addCleanup(engine.dispose)
        scripts=ScriptDirectory.from_config(Config('alembic.ini'))
        self.assertEqual(scripts.get_revision('logos_0030_change_proposals').down_revision,'logos_auth_remember_device')
        self.assertEqual(scripts.get_revision('logos_auth_remember_device').down_revision,'logos_0029_note_transfer')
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
                c.execute(text('DELETE FROM editorial_change_proposals WHERE publication_id=ANY(:ids)'),{'ids':[pubid,otherpub]})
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

        from components.editorial_change_proposals import content_hash
        draft='/api/editor/drafts/'+str(pubid);proposals=draft+'/proposals';public='/api/public/v1/sites/logos/publications/'+slug
        initial='<p>Первая статья</p>';version1=call('PUT',draft,200,{'expected_version':0,'title':'Статья','content':initial})
        call('POST',draft+'/publish',200,{'expected_version':1,'expected_state_version':0},account=1)
        before=call('GET',public,200,account=None)
        private='PRIVATE-PROPOSAL-'+uuid4().hex;proposed='<p>Предложение '+private+'</p>'
        payload={'uid':str(uuid4()),'base_version':1,'base_hash':content_hash('Статья',initial),'title':'Новая статья','content':proposed}
        call('POST',proposals,401,payload,account=None);call('POST',proposals,409,payload,account=1,actor=str(users[0]));call('POST',proposals,403,payload,origin_header='https://invalid.test')
        call('POST',proposals,422,{**payload,'content':'<script>bad</script>'});call('POST',proposals,409,{**payload,'base_hash':'0'*64})
        call('POST','/api/editor/drafts/'+str(otherpub)+'/proposals',404,payload)
        first=call('POST',proposals,200,payload);entry=proposals+'/'+first['id'];self.assertEqual(first['state'],'pending');self.assertEqual(first['current']['content'],initial)
        self.assertEqual(call('POST',proposals,200,payload),first);call('POST',proposals,409,{**payload,'title':'Changed'})
        self.assertEqual(call('GET',proposals,200,account=1)['items'],[]);call('GET',entry,404,account=1)
        call('GET',entry,409,account=1,actor=str(users[0]));self.assertEqual(call('GET',public,200,account=None),before)
        manual='<p>Ручная редакция, не терять</p>';manual_row=call('PUT',draft,200,{'expected_version':1,'title':'Статья','content':manual})
        self.assertEqual(manual_row['version'],2)
        conflict=call('GET',entry,200);self.assertEqual(conflict['state'],'conflict');self.assertEqual(conflict['base']['content'],initial);self.assertEqual(conflict['current']['content'],manual);self.assertEqual(conflict['proposed']['content'],proposed)
        stale={'uid':str(uuid4()),'action':'accept','expected_version':1,'expected_state_version':manual_row['state_version']}
        call('POST',entry+'/decision',409,stale)
        call('POST',entry+'/decision',409,{**stale,'expected_version':2})
        self.assertEqual(call('GET',draft,200),manual_row)
        # Reconciliation is a NEW proposal on the exact current revision. Preserve prior branch.
        merged=manual+'<p>Согласованное дополнение</p>'
        second_payload={'uid':str(uuid4()),'base_version':2,'base_hash':content_hash('Статья',manual),'title':'Статья','content':merged}
        second=call('POST',proposals,200,second_payload);self.assertEqual(second['state'],'pending')
        self.assertEqual(call('GET',draft,200),manual_row)
        decision={'uid':str(uuid4()),'action':'accept','expected_version':2,'expected_state_version':manual_row['state_version']}
        decision_path=proposals+'/'+second['id']+'/decision'
        call('POST',decision_path,409,decision,account=1,actor=str(users[0]))
        # Real other admin changes publication lifecycle without changing text version.
        published_v2=call('POST',draft+'/publish',200,{'expected_version':2,'expected_state_version':manual_row['state_version']},account=1)
        self.assertEqual(published_v2['version'],2)
        call('POST',decision_path,409,decision)
        self.assertEqual(call('GET',draft,200)['content'],manual)
        current=call('GET',entry,200);self.assertEqual(current['current']['state_version'],published_v2['state_version'])
        public_manual=call('GET',public,200,account=None)
        decision={**decision,'uid':str(uuid4()),'expected_state_version':published_v2['state_version']}
        accepted=call('POST',decision_path,200,decision);self.assertEqual(accepted['state'],'accepted');self.assertEqual(accepted['accepted_version'],3);self.assertEqual(accepted['current']['content'],merged)
        self.assertEqual(call('POST',decision_path,200,decision),accepted)
        call('POST',decision_path,409,{**decision,'uid':str(uuid4())})
        self.assertEqual(call('GET',public,200,account=None),public_manual)
        self.assertEqual(call('GET',draft+'/revisions/2',200)['content'],manual)
        later=call('PUT',draft,200,{'expected_version':3,'title':'Статья','content':merged+'<p>Поздний текст</p>'})
        replay=call('POST',decision_path,200,decision);self.assertEqual(replay['accepted_version'],3);self.assertEqual(replay['current'],later)
        rejected=call('POST',entry+'/decision',200,{'uid':str(uuid4()),'action':'reject','expected_version':4,'expected_state_version':later['state_version']})
        self.assertEqual(rejected['state'],'rejected');self.assertEqual(rejected['proposed']['content'],proposed);self.assertEqual(call('GET',draft,200),later)
        with engine.connect() as c:self.assertEqual(c.scalar(text('SELECT count(*) FROM editorial_change_proposals WHERE publication_id=:id'),{'id':pubid}),2)
        call('POST',draft+'/publish',200,{'expected_version':4,'expected_state_version':later['state_version']},account=1)
        dump=json.dumps(call('GET',public,200,account=None),ensure_ascii=False)
        self.assertIn('Ручная редакция',dump);self.assertNotIn(private,dump);self.assertNotIn(first['id'],dump);self.assertNotIn(second['id'],dump)
        with self.assertRaises(DBAPIError):command.downgrade(Config('alembic.ini'),'logos_auth_remember_device')
        cleanup();command.downgrade(Config('alembic.ini'),'logos_auth_remember_device');command.upgrade(Config('alembic.ini'),'head')
