"""L19-L22: actual isolated PostgreSQL + HTTPS public/editor lifecycle."""
import json,os,ssl
from unittest import TestCase,skipUnless
from urllib.error import HTTPError
from urllib.parse import urlencode,urlsplit
from urllib.request import Request,urlopen
from uuid import uuid4
from sqlalchemy import create_engine,text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from components.auth.editor_sessions import issue_after_verified_login

DSN=os.getenv('LOGOS_EDITOR_TEST_DSN');ORIGIN=os.getenv('LOGOS_EDITOR_TEST_HTTPS')

@skipUnless(DSN and ORIGIN,'Requires isolated PostgreSQL and HTTPS')
class EditorialArchiveHTTP(TestCase):
    def test_archive_classification_projects_and_courses(self):
        target=make_url(DSN);self.assertEqual(target.host,'127.0.0.1');self.assertTrue(target.database.endswith('_test'));self.assertEqual(urlsplit(ORIGIN).hostname,target.host);self.assertEqual(urlsplit(ORIGIN).scheme,'https')
        engine=create_engine(target);self.addCleanup(engine.dispose)
        uid=uuid4();pubs=[uuid4() for _ in range(3)];seed=uuid4().hex
        cat_ids=[];collections=[]
        with Session(engine) as db,db.begin():
            db.execute(text("""INSERT INTO users(uid,phone,email,password,firstname,surname,patronymic,monc,holy_orders,role,user_image,status,register_date,is_deleted) VALUES(:id,:unique,:email,'fixture-only','Тест','Редактор','Тест',false,false,999,'fixture','offline',now(),false)"""),{'id':uid,'unique':str(uid),'email':f'{uid}@example.test'})
            db.execute(text('INSERT INTO editor_grants(user_uid) VALUES(:id)'),{'id':uid})
            for i,pub in enumerate(pubs):
                db.execute(text("INSERT INTO publications(id,slug,title,content,source_type,is_published,published_at) VALUES(:id,:slug,:title,'<p>Учебный текст</p>','article',:visible,CASE WHEN :visible THEN now() ELSE NULL END)"),{'id':pub,'slug':f'archive-{seed}-{i}','title':f'Стенд архив {i}','visible':i==2})
            token=issue_after_verified_login(db,uid)
        def cleanup():
            with engine.begin() as db:
                for ident in collections:db.execute(text('DELETE FROM editorial_collections WHERE id=:id'),{'id':ident})
                for pub in pubs:db.execute(text('DELETE FROM publications WHERE id=:id'),{'id':pub})
                for cat in cat_ids:db.execute(text('DELETE FROM categories WHERE id=:id'),{'id':cat})
                db.execute(text('DELETE FROM users WHERE uid=:id'),{'id':uid})
        self.addCleanup(cleanup)
        context=ssl.create_default_context(cafile=os.environ['LOGOS_EDITOR_TEST_CERT']);cookie=f'__Secure-logos-editor={token}'
        def call(method,path,status,payload=None,auth=True):
            headers={'Origin':ORIGIN,'Sec-Fetch-Site':'same-origin'}
            if auth:headers['Cookie']=cookie
            data=None
            if payload is not None:data=json.dumps(payload,ensure_ascii=False).encode();headers['Content-Type']='application/json'
            try:response=urlopen(Request(ORIGIN+path,method=method,data=data,headers=headers),context=context,timeout=8)
            except HTTPError as error:response=error
            with response:
                body=response.read();self.assertEqual(response.status,status,body[:500]);return json.loads(body) if body else None
        E='/api/editor';P='/api/public/v1/sites/logos';D=E+'/drafts/'+str(pubs[0]);slug=f'archive-{seed}-0';article=P+'/publications/'+slug
        a,b=[call('POST',E+'/categories',201,{'slug':f'theology-{seed}-{i}','title':name}) for i,name in enumerate(('Библейское богословие','Практическое богословие'))]
        cat_ids.extend([a['id'],b['id']])
        with engine.begin() as db:db.execute(text('UPDATE publications SET category_id=:cat,draft_category_id=:cat WHERE id=:id'),{'cat':a['id'],'id':pubs[0]})
        types=call('GET',E+'/registry/publication-types',200)['items'];instruction=next(x for x in types if x['review_date_applicable'])
        payload={'author_ids':[],'source_ids':[],'abstract':'Проверочный уникальный материал','keywords':[],'additional_category_ids':[a['id'],b['id']], 'classification':{'publication_type_id':instruction['id'],'origin':'author','origin_source_id':None,'checked_on':'2026-12-20'}}
        def metadata(v,sv,fields,status=200):return call('POST',D+'/lifecycle',status,{'operation':'metadata','expected_version':v,'expected_state_version':sv,'metadata':fields})
        def listing(category,origin=''):
            return call('GET',P+'/publications?'+urlencode({'category':category,'origin':origin,'q':'Проверочный уникальный материал'}),200,auth=False)
        metadata(0,0,payload|{'additional_category_ids':[b['id'],b['id']]},422)
        metadata(0,0,payload|{'classification':payload['classification']|{'checked_on':'2026-02-31'}},422)
        v1=metadata(0,0,payload);self.assertEqual(v1['version'],1)
        self.assertEqual(listing(b['slug'])['pagination']['total'],0)
        call('POST',D+'/publish',200,{'expected_version':1,'expected_state_version':0})
        for cat in (a,b):
            data=listing(cat['slug']);self.assertEqual(data['pagination']['total'],1);self.assertEqual(data['items'][0]['category']['slug'],a['slug'])
        public=call('GET',article,200,auth=False)['item'];self.assertEqual([r['id'] for r in public['categories']],[a['id'],b['id']]);self.assertEqual(public['data']['data']['classification']['checked_on'],'2026-12-20');self.assertNotIn('additional_category_ids',public['data']['data']);self.assertEqual(listing(b['slug'],'archive')['pagination']['total'],0);self.assertEqual(listing(b['slug'],'author')['pagination']['total'],1)
        v2=metadata(1,1,payload|{'additional_category_ids':[],'classification':payload['classification']|{'checked_on':'2026-12-21'}})
        self.assertEqual(call('GET',article,200,auth=False)['item']['data']['data']['classification']['checked_on'],'2026-12-20')
        self.assertEqual(listing(b['slug'])['pagination']['total'],1)
        call('DELETE',E+'/categories/'+b['id'],409,{'expected_version':1})
        call('POST',D+'/publish',200,{'expected_version':v2['version'],'expected_state_version':1});self.assertEqual(listing(b['slug'])['pagination']['total'],0)
        restored=call('POST',D+'/lifecycle',200,{'operation':'restore_version','expected_version':v2['version'],'expected_state_version':2,'version':1});self.assertEqual(restored['metadata']['classification']['checked_on'],'2026-12-20');self.assertEqual(restored['metadata']['additional_category_ids'],[a['id'],b['id']])
        project={'slug':'culture-'+seed,'title':'Богословие и современная культура','description':'Учебная подборка','kind':'project','sort_order':1,'is_visible':True,'sections':[{'title':'Разборы','publication_ids':[str(pubs[0]),str(pubs[1])]}]}
        course={'slug':'parish-'+seed,'title':'Приход в информационном пространстве','description':'Учебное пособие','kind':'course','sort_order':2,'is_visible':True,'sections':[{'title':'Организация','publication_ids':[str(pubs[0]),str(pubs[1]),str(pubs[2])]}]}
        for value in (project,course):
            row=call('POST',E+'/registry/collections',201,value);collections.append(row['id'])
        self.assertEqual(len(call('GET',P+'/collections/'+project['slug'],200,auth=False)['item']['sections'][0]['items']),1)
        live=call('GET',P+'/collections/'+course['slug'],200,auth=False)['item'];self.assertEqual([row['id'] for row in live['sections'][0]['items']],[str(pubs[0]),str(pubs[2])]);self.assertNotIn(str(pubs[1]),json.dumps(live))
        links=call('GET',article,200,auth=False)['item']['collections'];current=next(row for row in links if row['slug']==course['slug']);self.assertIsNone(current['previous']);self.assertEqual(current['next']['id'],str(pubs[2]))
        reordered=course|{'sections':[{'title':'Организация','publication_ids':[str(pubs[2]),str(pubs[1]),str(pubs[0])]}],'expected_version':1}
        call('PUT',E+'/registry/collections/'+collections[1],200,reordered)
        current=next(row for row in call('GET',article,200,auth=False)['item']['collections'] if row['slug']==course['slug']);self.assertEqual(current['previous']['id'],str(pubs[2]));self.assertIsNone(current['next'])
        call('PUT',E+'/registry/collections/'+collections[1],409,course|{'expected_version':1,'sections':[{'title':'Устаревший раздел','publication_ids':[str(pubs[0])]}]})
        with engine.connect() as db:
            saved=db.execute(text('SELECT version,sections FROM editorial_collections WHERE id=:id'),{'id':collections[1]}).mappings().one()
            self.assertEqual(saved['version'],2);self.assertEqual(saved['sections'],reordered['sections'])
        call('PUT',E+'/registry/collections/'+collections[0],200,project|{'is_visible':False,'expected_version':1})
        call('GET',P+'/collections/'+project['slug'],404,auth=False)
        self.assertEqual(call('GET',article,200,auth=False)['item']['slug'],slug)

    def test_works_citations_attachments_and_course_pdf(self):
        from io import BytesIO
        from hashlib import sha256
        from reportlab.pdfgen import canvas
        from PIL import Image
        from components.editorial_media import prepare_editor_image,store_editor_image,media_usage
        from pypdf import PdfReader
        target=make_url(DSN);self.assertEqual(target.host,'127.0.0.1');self.assertTrue(target.database.endswith('_test'));self.assertEqual(urlsplit(ORIGIN).scheme,'https');self.assertEqual(urlsplit(ORIGIN).hostname,target.host)
        engine=create_engine(target);self.addCleanup(engine.dispose);uid=uuid4();pubs=[uuid4() for _ in range(3)];seed=uuid4().hex;registry=[];assets=[];collections=[]
        with Session(engine) as db,db.begin():
            db.execute(text("""INSERT INTO users(uid,phone,email,password,firstname,surname,patronymic,monc,holy_orders,role,user_image,status,register_date,is_deleted) VALUES(:id,:unique,:email,'fixture-only','Тест','Редактор','Тест',false,false,999,'fixture','offline',now(),false)"""),{'id':uid,'unique':str(uid),'email':f'{uid}@example.test'})
            db.execute(text('INSERT INTO editor_grants(user_uid) VALUES(:id)'),{'id':uid})
            for i,pub in enumerate(pubs):
                db.execute(text("INSERT INTO publications(id,slug,title,content,source_type,is_published,published_at) VALUES(:id,:slug,:title,:content,'article',:visible,CASE WHEN :visible THEN now() ELSE NULL END)"),{'id':pub,'slug':f'context-{seed}-{i}','title':['Стендовая первая глава','PRIVATE-HIDDEN-CHAPTER','Стендовая последняя глава'][i],'content':('<p>Длинный проверочный кириллический текст. </p>'*120 if i==0 else '<p>Контрольная глава</p>'),'visible':i==2})
            token=issue_after_verified_login(db,uid)
            files=[]
            for i in range(2):
                out=BytesIO();pdf=canvas.Canvas(out);pdf.drawString(50,700,f'Synthetic attachment {i}');pdf.showPage();pdf.save();raw=out.getvalue()
                asset=store_editor_image(db,prepare_editor_image(raw,'application/pdf',f'Приложение {i}.pdf'));assets.append(asset['id']);files.append(raw)
            image=BytesIO();Image.new('RGB',(100,80),'#abcdef').save(image,'PNG');illustration=store_editor_image(db,prepare_editor_image(image.getvalue(),'image/png','Иллюстрация.png'))['id'];assets.append(illustration)
            db.execute(text('UPDATE publications SET content=content || :html WHERE id=:id'),{'id':pubs[0],'html':f'<img data-logos-editor-image="{illustration}" alt="Стендовая иллюстрация">'})
        def cleanup():
            with engine.begin() as db:
                for ident in collections:db.execute(text('DELETE FROM editorial_collections WHERE id=:id'),{'id':ident})
                for pub in pubs:db.execute(text('DELETE FROM publications WHERE id=:id'),{'id':pub})
                for table_name,ident in reversed(registry):db.execute(text(f'DELETE FROM {table_name} WHERE id=:id'),{'id':ident})
                for ident in assets:db.execute(text('DELETE FROM media_assets WHERE id=:id'),{'id':ident})
                db.execute(text('DELETE FROM users WHERE uid=:id'),{'id':uid})
        self.addCleanup(cleanup)
        tls=ssl.create_default_context(cafile=os.environ['LOGOS_EDITOR_TEST_CERT']);cookie=f'__Secure-logos-editor={token}'
        def call(method,path,status,payload=None,auth=True,binary=False):
            headers={'Origin':ORIGIN,'Sec-Fetch-Site':'same-origin'}
            if auth:headers['Cookie']=cookie
            data=None
            if payload is not None:data=json.dumps(payload,ensure_ascii=False).encode();headers['Content-Type']='application/json'
            try:response=urlopen(Request(ORIGIN+path,method=method,data=data,headers=headers),context=tls,timeout=22)
            except HTTPError as error:response=error
            with response:
                body=response.read();self.assertEqual(response.status,status,body[:500]);return (body,response.headers) if binary else (json.loads(body) if body else None)
        E='/api/editor';P='/api/public/v1/sites/logos';D=E+'/drafts/'+str(pubs[0]);slug=f'context-{seed}-0';article=P+'/publications/'+slug
        author=call('POST',E+'/registry/authors',201,{'name':'Синтетический автор','biography':'Только стенд'});registry.append(('editorial_authors',author['id']))
        source=call('POST',E+'/registry/sources',201,{'description':'Стендовый источник','url':'https://example.test/reference','archive_reference':'Архивный шифр 123','author_id':author['id'],'work_title':'Синтетический труд','edition':'Стендовое издание'});registry.append(('editorial_sources',source['id']))
        works=[]
        for title,characters in [('Ведьмак 3: Дикая Охота','Сианна, Деттлафф'),('Cyberpunk 2077','Джошуа Стивенсон')]:
            row=call('POST',E+'/registry/works',201,{'title':title,'kind':'game','year':None,'genre':'','creators':'','characters':characters,'questions':'Синтетическая тема'});registry.append(('editorial_works',row['id']));works.append(row['id'])
        call('GET',P+'/works/'+works[0],404,auth=False);call('GET',P+'/sources/'+source['id'],404,auth=False)
        ctx={'work_ids':works,'spoiler_warning':True,'scripture':[{'book':'Матфей','chapter':6,'verse_start':9,'verse_end':13,'translation':'','source_id':None,'excerpt':'','verified':False},{'book':'Лука','chapter':1,'verse_start':1,'verse_end':1,'translation':'Стендовая проверка','source_id':source['id'],'excerpt':'Синтетический текст стенда — не библейская цитата','verified':True}], 'patristic':[{'source_id':source['id'],'locator':'Глава 2, с. 7','mode':'paraphrase'},{'source_id':source['id'],'locator':'Глава 3, с. 8','mode':'quote'}],'attachments':[{'asset_id':assets[0],'description':'Памятка'}]}
        payload={'author_ids':[],'source_ids':[source['id']],'abstract':'','keywords':[],'reading_context':ctx,'classification':{'publication_type_id':None,'origin':'archive','origin_source_id':source['id'],'checked_on':None}}
        def metadata(v,sv,value,status=200):return call('POST',D+'/lifecycle',status,{'operation':'metadata','expected_version':v,'expected_state_version':sv,'metadata':value})
        bad=ctx|{'scripture':[ctx['scripture'][0]|{'chapter':999}]};metadata(0,0,payload|{'reading_context':bad},422)
        bad=ctx|{'scripture':[ctx['scripture'][1]|{'verified':False}]};metadata(0,0,payload|{'reading_context':bad},422)
        v1=metadata(0,0,payload);self.assertEqual(v1['metadata']['bibliography'][0]['work_author']['name'],'Синтетический автор');self.assertEqual(v1['metadata']['reading_context']['scripture'][0]['reference'],'Матфей 6:9–13')
        self.assertEqual(v1['metadata']['reading_context']['attachments'][0]['sha256'],sha256(files[0]).hexdigest())
        call('GET',article+'/attachments/'+assets[0],404,auth=False,binary=True)
        call('POST',D+'/publish',200,{'expected_version':1,'expected_state_version':0,'include_images':True})
        public=call('GET',article,200,auth=False)['item'];self.assertTrue(public['reading_context']['spoiler_warning']);self.assertNotIn('sha256',public['reading_context']['attachments'][0]);self.assertEqual(public['reading_context']['works'][1]['title'],'Cyberpunk 2077')
        data,headers=call('GET',article+'/attachments/'+assets[0],200,auth=False,binary=True);self.assertEqual(data,files[0]);self.assertIn('attachment',headers['Content-Disposition']);self.assertIn('no-store',headers['Cache-Control'])
        call('GET',article+'/attachments/'+assets[1],404,auth=False,binary=True)
        self.assertEqual(call('GET',P+'/works/'+works[0],200,auth=False)['items'][0]['slug'],slug)
        self.assertEqual(call('GET',P+'/sources/'+source['id'],200,auth=False)['item']['work_title'],'Синтетический труд')
        self.assertTrue(any(row['id']==source['id'] for row in call('GET',P+'/sources',200,auth=False)['items']))
        course={'slug':'course-'+seed,'title':'Стендовое пособие','description':'Проверка кириллицы, длинных глав и приложений','kind':'course','sort_order':0,'is_visible':True,'sections':[{'title':'Учебные главы','publication_ids':[str(pubs[0]),str(pubs[1]),str(pubs[2])]}]}
        row=call('POST',E+'/registry/collections',201,course);collections.append(row['id']);pdf=P+'/collections/'+course['slug']+'/pdf'
        html,_=call('GET','/projects/'+course['slug'],200,auth=False,binary=True)
        self.assertIn('Скачать пособие (PDF)',html.decode());self.assertNotIn('PRIVATE-HIDDEN-CHAPTER',html.decode())
        html,_=call('GET','/catalog/materials/'+slug,200,auth=False,binary=True);document=html.decode()
        self.assertLess(document.index('материал содержит спойлеры'),document.index('Длинный проверочный кириллический текст'))
        self.assertIn('Матфей 6:9–13',document);self.assertIn('Приложение 0.pdf',document);self.assertIn('Синтетический труд',document);self.assertIn('Источник происхождения:',document)
        html,_=call('GET','/sources/'+source['id'],200,auth=False,binary=True);self.assertIn('Синтетический труд',html.decode())
        html,_=call('GET','/works/'+works[0],200,auth=False,binary=True);self.assertIn('Ведьмак 3',html.decode())
        html,_=call('GET','/sources',200,auth=False,binary=True);self.assertIn('Синтетический труд',html.decode())
        html,_=call('GET','/sitemap.xml',200,auth=False,binary=True);self.assertIn('/projects/'+course['slug'],html.decode());self.assertIn('/works/'+works[0],html.decode())

        raw,_=call('GET',pdf,200,auth=False,binary=True);doc=PdfReader(BytesIO(raw));self.assertGreaterEqual(len(doc.pages),4);content='\n'.join(page.extract_text() or '' for page in doc.pages)
        content=' '.join(content.split())  # PDF line wrapping does not change the extracted wording.
        for value in ('Стендовое пособие','Оглавление','Стендовая первая глава','Стендовая последняя глава','Приложения','Стендовый источник','Стендовая иллюстрация'):self.assertIn(value,content)
        self.assertNotIn('PRIVATE-HIDDEN-CHAPTER',content);self.assertLess(content.index('Стендовая первая глава'),content.index('Стендовая последняя глава'))
        def pdf_text(path):
            raw,_=call('GET',path,200,auth=False,binary=True)
            return '\n'.join(page.extract_text() or '' for page in PdfReader(BytesIO(raw)).pages)
        def assert_reference_text(content,old=True):
            content=' '.join(content.split())
            for value in ('Библейские ссылки','Матфей 6:9–13','Лука 1:1','Стендовая проверка','Святоотеческие ссылки','Глава 2, с. 7','Пересказ','Глава 3, с. 8','Прямая цитата','Синтетический автор','Синтетический труд','Архивный шифр 123','https://example.test/reference','Источник [1]'):
                self.assertIn(value,content)
            self.assertLess(content.index('материал содержит спойлеры'),content.index('Длинный проверочный кириллический текст'))
            self.assertEqual(content.count('Проверенный текст:'),1)
            if old:
                self.assertIn('Стендовое издание',content);self.assertNotIn('PRIVATE-NEW-EDITION',content)
                self.assertIn('Синтетический текст стенда — не библейская цитата',content)
                self.assertNotIn('PRIVATE-NEW-EXCERPT',content)
            else:
                self.assertIn('PRIVATE-NEW-EDITION',content);self.assertIn('PRIVATE-NEW-EXCERPT',content)
                self.assertNotIn('Стендовое издание',content)
        assert_reference_text(content)
        assert_reference_text(pdf_text(article+'/pdf'))
        # Changing current source registry and working draft cannot rewrite either published PDF.
        updated=call('PUT',E+'/registry/sources/'+source['id'],200,{'description':'Стендовый источник','url':'https://example.test/reference','archive_reference':'Архивный шифр 123','author_id':author['id'],'work_title':'Синтетический труд','edition':'PRIVATE-NEW-EDITION','expected_version':source['version']})
        v2=metadata(1,1,payload|{'source_refresh':{source['id']:updated['version']},'reading_context':ctx|{'scripture':[ctx['scripture'][0],ctx['scripture'][1]|{'excerpt':'PRIVATE-NEW-EXCERPT'}],'attachments':[{'asset_id':assets[1],'description':'Новая памятка'}]}})
        assert_reference_text(pdf_text(article+'/pdf'))
        assert_reference_text(pdf_text(pdf))
        self.assertEqual(call('GET',article+'/attachments/'+assets[0],200,auth=False,binary=True)[0],files[0]);call('GET',article+'/attachments/'+assets[1],404,auth=False,binary=True)
        call('POST',D+'/publish',200,{'expected_version':v2['version'],'expected_state_version':1,'include_images':True});call('GET',article+'/attachments/'+assets[0],404,auth=False,binary=True);self.assertEqual(call('GET',article+'/attachments/'+assets[1],200,auth=False,binary=True)[0],files[1])
        with Session(engine) as db,db.begin():self.assertTrue(any(media_usage(db,assets[0]).values()))
        call('PUT',E+'/registry/collections/'+row['id'],200,course|{'sections':[{'title':'Учебные главы','publication_ids':[str(pubs[2]),str(pubs[1]),str(pubs[0])]}],'expected_version':1})
        raw,_=call('GET',pdf,200,auth=False,binary=True);content='\n'.join(page.extract_text() or '' for page in PdfReader(BytesIO(raw)).pages);self.assertLess(content.index('Стендовая последняя глава'),content.index('Стендовая первая глава'));self.assertIn('Новая памятка',content)
        assert_reference_text(content,old=False);assert_reference_text(pdf_text(article+'/pdf'),old=False)
        call('POST',D+'/lifecycle',200,{'operation':'withdraw','expected_version':v2['version'],'expected_state_version':2});raw,_=call('GET',pdf,200,auth=False,binary=True);content='\n'.join(page.extract_text() or '' for page in PdfReader(BytesIO(raw)).pages);self.assertNotIn('Стендовая первая глава',content);call('GET',article+'/attachments/'+assets[1],404,auth=False,binary=True);call('GET',P+'/works/'+works[0],404,auth=False)
