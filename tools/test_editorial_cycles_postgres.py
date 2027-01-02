"""M11 actual PostgreSQL/HTTPS hierarchy, live-only order, SSR and bounded PDF."""
import json,os,ssl
from io import BytesIO
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import build_opener,HTTPSHandler,ProxyHandler,Request
from unittest import TestCase
from uuid import uuid4
from sqlalchemy import create_engine,text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from components.auth.editor_sessions import issue_after_verified_login
from pypdf import PdfReader

class Cycles(TestCase):
    def test_existing_collection_upgrade_and_volume(self):
        target=make_url(os.environ['LOGOS_EDITOR_TEST_DSN']);origin=os.environ['LOGOS_EDITOR_TEST_HTTPS']
        self.assertEqual(target.host,'127.0.0.1');self.assertTrue(target.database.endswith('_test'));self.assertEqual((urlsplit(origin).scheme,urlsplit(origin).hostname),('https','127.0.0.1'))
        engine=create_engine(target);self.addCleanup(engine.dispose)
        users=[uuid4(),uuid4(),uuid4()];tokens=[];pubs=[uuid4() for _ in range(11)];seed=uuid4().hex;collections=[]
        with Session(engine) as db,db.begin():
            for uid,role in zip(users,['admin','admin','author']):
                db.execute(text("""INSERT INTO users(uid,phone,email,password,firstname,surname,patronymic,monc,holy_orders,role,user_image,status,register_date,is_deleted) VALUES(:id,:phone,:email,'fixture-only','Тест','','',false,false,999,'fixture','offline',now(),false)"""),{'id':uid,'phone':str(uid),'email':f'{uid}@example.test'})
                db.execute(text("INSERT INTO editor_grants(user_uid,editor_role) VALUES(:uid,:role)"),{'uid':uid,'role':role});tokens.append(issue_after_verified_login(db,uid))
            for i,uid in enumerate(pubs):
                db.execute(text("INSERT INTO publications(id,slug,title,content,source_type,is_published,published_at,owner_uid) VALUES(:id,:slug,:title,:content,'article',:visible,CASE WHEN :visible THEN now() ELSE NULL END,:owner)"),{'id':uid,'slug':f'cycle-{seed}-{i}','title':f'Уникальная глава {i:02}' if i!=10 else 'НЕПУБЛИЧНАЯ ГЛАВА','content':f'<p>Синтетический текст {i:02}</p>','visible':i!=10,'owner':users[0]})
        def cleanup():
            with engine.begin() as c:
                for uid in collections:c.execute(text('DELETE FROM editorial_collections WHERE id=:id'),{'id':uid})
                c.execute(text('DELETE FROM publication_published_revisions WHERE publication_id=ANY(:ids)'),{'ids':pubs})
                c.execute(text('DELETE FROM publication_draft_revisions WHERE publication_id=ANY(:ids)'),{'ids':pubs})
                c.execute(text('DELETE FROM publications WHERE id=ANY(:ids)'),{'ids':pubs})
                c.execute(text('DELETE FROM users WHERE uid=ANY(:ids)'),{'ids':users})
        self.addCleanup(cleanup)
        def call(method,path,status,body=None,account=0,actor='default',origin_header=origin,binary=False):
            h={'Origin':origin_header,'Sec-Fetch-Site':'same-origin'};raw=None
            if account is not None:
                h['Cookie']='__Secure-logos-editor='+tokens[account]
                if actor=='default':actor=str(users[account])
            if actor not in ('default',None):h['X-Logos-Research-Actor']=actor
            if body is not None:raw=json.dumps(body,ensure_ascii=False).encode();h['Content-Type']='application/json'
            opener=build_opener(ProxyHandler({}),HTTPSHandler(context=ssl.create_default_context(cafile=os.environ['LOGOS_EDITOR_TEST_CERT'])))
            try:r=opener.open(Request(origin+path,method=method,data=raw,headers=h),timeout=30)
            except HTTPError as exc:r=exc
            with r:
                raw=r.read();self.assertEqual(r.status,status,(method,path,r.status,raw[:200]))
                if binary:return raw
                return json.loads(raw) if r.headers.get('Content-Type','').startswith('application/json') else raw.decode()
        private='/api/editor/registry/collections';public='/api/public/v1/sites/logos/collections/';slug='cycles-'+seed
        legacy={'slug':slug,'title':'Курс fixture','description':'Только синтетические материалы','kind':'course','sort_order':1,'is_visible':True,'sections':[{'title':'Старый раздел','publication_ids':[str(pubs[0]),str(pubs[10])]}]}
        old=call('POST',private,201,legacy,actor=None);collections.append(old['id']);entry=private+'/'+old['id'];pubpath=public+slug
        flat=call('GET',pubpath,200,account=None)['item'];self.assertEqual(flat['sections'],[{'title':'Старый раздел','items':[{'id':str(pubs[0]),'title':'Уникальная глава 00','slug':f'cycle-{seed}-0','category_slug':'materials'}]}])
        updated=call('PUT',entry,200,{**legacy,'expected_version':1},actor=None);self.assertEqual(updated['version'],2)
        root,arc,chapter,root2,hidden=(str(uuid4()) for _ in range(5))
        def section(id,parent,title,ids=(),spoiler=False):return {'id':id,'parent_id':parent,'title':title,'publication_ids':[str(i) for i in ids],'spoiler_warning':spoiler}
        sections=[section(root,None,'Цикл A'),section(arc,root,'Первая арка',pubs[:4],True),section(chapter,arc,'Глубокий раздел',pubs[4:8]),section(root2,None,'Цикл B',pubs[8:10]),section(hidden,None,'НЕПУБЛИЧНЫЙ РАЗДЕЛ',pubs[10:])]
        payload={**legacy,'section_schema':2,'sections':sections,'expected_version':2}
        call('PUT',entry,422,payload,actor=None);call('PUT',entry,409,payload,account=1,actor=str(users[0]));call('PUT',entry,403,payload,account=2);call('PUT',entry,403,payload,origin_header='https://invalid.test')
        call('PUT',entry,422,{**payload,'sections':[dict(sections[0],parent_id=root)]})
        call('PUT',entry,422,{**payload,'sections':[sections[0],sections[1],sections[2],section(str(uuid4()),chapter,'Слишком глубоко')]})
        call('PUT',entry,422,{**payload,'sections':[sections[0],sections[1],dict(sections[2],publication_ids=[str(pubs[0])])]})
        call('PUT',entry,422,{**payload,'sections':[sections[0],sections[1],sections[3],sections[2]]})
        structured=call('PUT',entry,200,payload);self.assertEqual(structured['version'],3);self.assertEqual(structured['sections'],sections)
        # Actual registry pagination with 51 extra unpublished/hidden fixtures.
        with engine.begin() as db:
            for i in range(51):
                identifier=uuid4();collections.append(identifier)
                db.execute(text("INSERT INTO editorial_collections(id,slug,title,description,kind,sort_order,is_visible,sections,version) VALUES(:id,:slug,'Hidden fixture','','project',0,false,'[]'::jsonb,1)"),{'id':identifier,'slug':'hidden-cycle-'+seed+'-'+str(i)})
        page=call('GET',private,200);self.assertEqual(len(page['items']),50);self.assertTrue(page['next_before'])
        tail=call('GET',private+'?before='+page['next_before'],200);self.assertGreaterEqual(len(tail['items']),2);self.assertFalse(set(x['id'] for x in page['items'])&set(x['id'] for x in tail['items']))

        call('PUT',entry,409,{**legacy,'expected_version':3},actor=None)
        call('PUT',entry,409,payload)
        item=call('GET',pubpath,200,account=None)['item'];self.assertEqual([s['id'] for s in item['sections']],[root,arc,chapter,root2]);self.assertEqual([s['depth'] for s in item['sections']],[0,1,2,0]);self.assertEqual([s['spoiler_warning'] for s in item['sections']],[False,True,True,False])
        self.assertNotIn(str(pubs[10]),json.dumps(item));self.assertNotIn(hidden,json.dumps(item));self.assertEqual(item['pdf_volumes'],[{'number':1,'chapter_count':8},{'number':2,'chapter_count':2}])
        article=call('GET','/api/public/v1/sites/logos/publications/'+f'cycle-{seed}-7',200,account=None)['item']
        membership=next(c for c in article['collections'] if c['slug']==slug);self.assertEqual(membership['next']['id'],str(pubs[8]));self.assertTrue(membership['previous']['spoiler_warning'])
        ssr=call('GET','/projects/'+slug,200,account=None);self.assertIn('Первая арка',ssr);self.assertIn('<h4',ssr);self.assertIn('Предупреждение о спойлерах',ssr);self.assertNotIn('НЕПУБЛИЧНЫЙ РАЗДЕЛ',ssr);self.assertIn('expected_revision=',ssr)
        pdf=pubpath+'/pdf?volume='
        revision=item['pdf_revision']
        call('GET',pdf+'3&expected_revision='+revision,404,account=None)
        call('GET',pdf+'1&expected_revision='+'0'*64,409,account=None)
        call('GET',pdf+'1',422,account=None)
        def contents(number,rev):
            data=call('GET',pdf+str(number)+'&expected_revision='+rev,200,account=None,binary=True)
            return '\n'.join(page.extract_text() or '' for page in PdfReader(BytesIO(data)).pages)
        first=contents(1,revision);second=contents(2,revision)
        self.assertIn('Уникальная глава 00',first);self.assertIn('Уникальная глава 07',first);self.assertNotIn('Уникальная глава 08',first);self.assertIn('Уникальная глава 08',second);self.assertIn('Уникальная глава 09',second);self.assertNotIn('Уникальная глава 00',second);self.assertNotIn('НЕПУБЛИЧНАЯ',first+second)
        # Renaming/reordering preserves section identity and invalidates volume revision.
        renamed=[{**sections[0],'title':'Переименованный цикл'},*sections[1:]]
        changed=call('PUT',entry,200,{**payload,'expected_version':3,'sections':renamed});self.assertEqual([s['id'] for s in changed['sections']],[s['id'] for s in sections])
        call('GET',pdf+'1&expected_revision='+revision,409,account=None)
        item2=call('GET',pubpath,200,account=None)['item'];self.assertNotEqual(item2['pdf_revision'],revision)
        # Update one live legacy chapter through the existing real draft/publish workflow.
        draft='/api/editor/drafts/'+str(pubs[0])
        call('PUT',draft,200,{'expected_version':0,'title':'Уникальная глава 00','content':'<p>Новая редакция главы</p>'})
        call('POST',draft+'/publish',200,{'expected_version':1,'expected_state_version':0})
        call('GET',pdf+'1&expected_revision='+item2['pdf_revision'],409,account=None)
