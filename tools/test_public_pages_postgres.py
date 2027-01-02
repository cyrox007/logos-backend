"""Real GET/HEAD, redirects, pre-render and sitemap on isolated pytest-free HTTPS stand."""
from html.parser import HTMLParser
import json
import os
import ssl
from unittest import TestCase, skipUnless
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import build_opener, HTTPSHandler, HTTPRedirectHandler, Request
from uuid import uuid4
from xml.etree import ElementTree as ET

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from tools.parallel_lane_fixture import full_scale_parallel

_DSN=os.getenv('LOGOS_EDITOR_TEST_DSN')
_ORIGIN=os.getenv('LOGOS_EDITOR_TEST_HTTPS')


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class HeadData(HTMLParser):
    def __init__(self,body):
        super().__init__();self.canonical=[];self.meta={};self.script=None;self.data=[];self.feed(body)
    def handle_starttag(self,tag,attrs):
        values=dict(attrs)
        if tag=='link' and values.get('rel')=='canonical': self.canonical.append(values.get('href'))
        if tag=='meta': self.meta[values.get('name') or values.get('property')]=values.get('content')
        if tag=='script':
            self.script=values.get('data-logos-seo')=='page'
    def handle_endtag(self,tag):
        if tag=='script': self.script=None
    def handle_data(self,data):
        if self.script: self.data.append(data)


@skipUnless(_DSN and _ORIGIN,'Requires isolated local PostgreSQL and HTTPS with hosted frontend')
class PublicPagesHTTPContract(TestCase):
    def test_cover_requires_current_approved_copy_path(self):
        from handlers.main.public_pages import _cover
        publication=str(uuid4()); image=str(uuid4()); origin=_ORIGIN
        path=f'/api/public/v1/sites/logos/publications/{publication}/images/{image}'
        row={'id':publication,'cover_image':{'url':path,'alt':'Обложка'}}
        self.assertEqual(_cover(row,origin),origin+path)
        self.assertIsNone(_cover({'id':publication},origin))
        self.assertIsNone(_cover(row|{'id':str(uuid4())},origin))
        self.assertIsNone(_cover(row|{'cover_image':{'url':'/api/editor/media/private/preview'}},origin))
        self.assertIsNone(_cover(row|{'cover_image':{'url':'https://example.test/cover.png'}},origin))

    def test_native_image_links_preserve_sanitized_source(self):
        from handlers.main.public_pages import _reading_image_links
        path = f'/api/public/v1/sites/logos/publications/{uuid4()}/images/{uuid4()}'
        cover = f'/api/public/v1/sites/logos/categories/{uuid4()}/cover/{uuid4()}'
        image = f'<img src="{path}" alt="A &amp; &quot;Б&quot;" loading="lazy">'
        second = f'<img src="{cover}" alt="">'
        linked = f'<a href="/catalog/materials/sample">{image}</a>'
        unsafe = '<img src="/api/editor/media/private/preview"><img src="https://example.test/x.png">'
        wrong = f'<img src="{path}?x=1"><img src="{path}" src="/unsafe">'
        before = '<h2>Название</h2>\n<figure>' + image + '<figcaption>Текст &amp; <a href="/catalog/materials/sample">Источник</a></figcaption></figure>\n' + linked + second + unsafe + wrong
        expected = before.replace(image, f'<a class="article-image-zoom" href="{path}" aria-label="Открыть изображение: A &amp; &quot;Б&quot;">{image}</a>', 1).replace(second, f'<a class="article-image-zoom" href="{cover}" aria-label="Открыть изображение">{second}</a>')
        self.assertEqual(_reading_image_links(before), expected)
        self.assertEqual(_reading_image_links(expected), expected)

    def test_root_rubric_menu_uses_public_taxonomy_in_settings_and_html(self):
        target=make_url(_DSN)
        self.assertEqual(target.host,'127.0.0.1')
        self.assertTrue(target.database.endswith('_test'))
        self.assertEqual(urlsplit(_ORIGIN).hostname,target.host)
        self.assertEqual(urlsplit(_ORIGIN).scheme,'https')
        engine=create_engine(target)
        self.addCleanup(engine.dispose)
        opener=build_opener(NoRedirect(),HTTPSHandler(context=ssl.create_default_context(cafile=os.environ['LOGOS_EDITOR_TEST_CERT'])))
        suffix=uuid4().hex; first,second,child,hidden=uuid4(),uuid4(),uuid4(),uuid4()
        first_slug='a-'+suffix; second_slug='b-'+suffix; child_slug='child-'+suffix; hidden_slug='hidden-'+suffix
        old_slug='old-'+suffix; renamed_slug='renamed-'+suffix
        info_id,hidden_info_id,course_id,project_id,hidden_project_id=[uuid4() for _ in range(5)]
        info_slug='info-'+suffix; hidden_info_slug='private-'+suffix
        course_slug='course-'+suffix; project_slug='project-'+suffix; hidden_project_slug='private-project-'+suffix
        with engine.begin() as conn:
            original=conn.execute(text('SELECT values FROM site_settings WHERE id=1')).scalar_one()
            for uid,slug,title,parent,visible,order in [
                (second,second_slug,'Вторая рубрика',None,True,-10000),
                (first,first_slug,'Первая <рубрика>',None,True,-10000),
                (child,child_slug,'Подрубрика',first,True,-10000),
                (hidden,hidden_slug,'Скрытая рубрика',None,False,-10000),
            ]:
                conn.execute(text('INSERT INTO categories(id,slug,title,parent_id,is_visible,sort_order) VALUES(:id,:slug,:title,:parent,:visible,:order)'),dict(id=uid,slug=slug,title=title,parent=parent,visible=visible,order=order))
            conn.execute(text('INSERT INTO category_slug_aliases(slug,category_id) VALUES(:slug,:id)'),dict(slug=old_slug,id=first))
            for uid,slug,visible in [(info_id,info_slug,True),(hidden_info_id,hidden_info_slug,False)]:
                conn.execute(text("INSERT INTO pages(id,slug,title,is_published) VALUES(:id,:slug,'Информация стенда',:visible)"),dict(id=uid,slug=slug,visible=visible))
            for uid,slug,kind,visible in [(course_id,course_slug,'course',True),(project_id,project_slug,'project',True),(hidden_project_id,hidden_project_slug,'project',False)]:
                conn.execute(text("INSERT INTO editorial_collections(id,slug,title,description,kind,sort_order,is_visible,sections,version) VALUES(:id,:slug,'Подборка стенда','',:kind,0,:visible,'[]'::jsonb,1)"),dict(id=uid,slug=slug,kind=kind,visible=visible))
        def cleanup():
            with engine.begin() as conn:
                conn.execute(text('UPDATE site_settings SET values=CAST(:data AS jsonb) WHERE id=1'),dict(data=json.dumps(original)))
                for uid in (course_id,project_id,hidden_project_id): conn.execute(text('DELETE FROM editorial_collections WHERE id=:id'),dict(id=uid))
                for uid in (info_id,hidden_info_id): conn.execute(text('DELETE FROM pages WHERE id=:id'),dict(id=uid))
                conn.execute(text('DELETE FROM category_slug_aliases WHERE category_id=:id'),dict(id=first))
                for uid in (child,first,second,hidden): conn.execute(text('DELETE FROM categories WHERE id=:id'),dict(id=uid))
        self.addCleanup(cleanup)
        def configure(menu,footer=None):
            with engine.begin() as conn:
                conn.execute(text('UPDATE site_settings SET values=CAST(:data AS jsonb) WHERE id=1'),dict(data=json.dumps({**original,'menu':menu,'footer_menu':footer})))
        def call(path,status=200,headers=None):
            try:
                result=opener.open(Request(_ORIGIN+path,headers=headers or {}),timeout=7)
            except HTTPError as exc: result=exc
            with result:
                body=result.read();self.assertEqual(result.status,status,body[:300]);return body,result.headers
        def settings(headers=None):
            body,h=call('/api/public/v1/sites/logos/settings',headers=headers)
            return json.loads(body)['settings'],h
        def html_menu(path):
            body,_=call(path)
            class MainNav(HTMLParser):
                def __init__(self): super().__init__();self.in_nav=False;self.count=0;self.links=[];self.item=None
                def handle_starttag(self,tag,attrs):
                    attrs=dict(attrs)
                    if tag=='nav' and attrs.get('aria-label')=='Основная навигация': self.in_nav=True;self.count+=1
                    if self.in_nav and tag=='a': self.item={'path':attrs['href'],'label':''}
                def handle_data(self,value):
                    if self.item is not None: self.item['label']+=value
                def handle_endtag(self,tag):
                    if tag=='a' and self.item is not None: self.links.append(self.item);self.item=None
                    if tag=='nav' and self.in_nav: self.in_nav=False
            nav=MainNav();nav.feed(body.decode());self.assertEqual(nav.count,1);return nav.links
        categories=json.loads(call('/api/public/v1/sites/logos/categories')[0])['items']
        roots=[{'label':r['title'],'path':'/catalog/'+r['slug']} for r in categories if r['parent_id'] is None]
        # Visible empty categories intentionally participate, using existing public catalog policy.
        self.assertLess(roots.index({'label':'Первая <рубрика>','path':'/catalog/'+first_slug}),roots.index({'label':'Вторая рубрика','path':'/catalog/'+second_slug}))
        self.assertNotIn('/catalog/'+hidden_slug,[r['path'] for r in roots])
        self.assertNotIn('/catalog/'+child_slug,[r['path'] for r in roots])
        defaults=[{'label':'Главная','path':'/'},{'label':'Каталог знаний','path':'/catalog'},{'label':'Словарь','path':'/dictionary'},{'label':'Источники','path':'/sources'},{'label':'О проекте','path':'/#principles'}]
        configure(None)
        current,h=settings()
        self.assertEqual(current['menu'],defaults+roots)
        self.assertIsNone(current['footer_menu'])
        self.assertEqual(html_menu('/'),defaults+roots)
        self.assertEqual(html_menu('/materials'),defaults+roots)
        # Preserve default route behavior, real alias redirects and custom menu/filter policy.
        _,redirect=call('/catalog/'+old_slug,301);self.assertEqual(redirect['Location'],'/catalog/'+first_slug)
        call('/catalog/'+hidden_slug,404)
        call('/catalog/'+child_slug,200)
        custom=[{'label':'Каталог','path':'/catalog'},{'label':'Информация','path':'/info/'+info_slug},{'label':'Курс','path':'/projects/'+course_slug},{'label':'Проект','path':'/projects/'+project_slug}]
        footer=[{'label':'О нас','path':'/info/'+info_slug}]
        persisted=custom+[{'label':'Не публиковать','path':'/info/'+hidden_info_slug},{'label':'Не публиковать','path':'/projects/'+hidden_project_slug}]
        # Old/raw stored category links cannot create duplicates or expose a hidden/subrubric.
        persisted += [{'label':'Старый адрес','path':'/catalog/'+slug} for slug in (old_slug,first_slug,child_slug,hidden_slug)]
        configure(persisted,footer)
        current,h=settings();self.assertEqual(current['menu'],custom+roots);self.assertEqual(current['footer_menu'],footer)
        self.assertEqual(html_menu('/catalog/'+first_slug),custom+roots)
        # Auth header cannot change the public read-only response; settings row remains unmodified.
        other,_=settings({'Cookie':'__Secure-logos-editor=synthetic-invalid'});self.assertEqual(other,current)
        with engine.begin() as conn:
            self.assertEqual(conn.execute(text('SELECT values FROM site_settings WHERE id=1')).scalar_one()['menu'],persisted)
            conn.execute(text('UPDATE categories SET slug=:slug,title=:title WHERE id=:id'),dict(slug=renamed_slug,title='Новое название',id=first))
            conn.execute(text('INSERT INTO category_slug_aliases(slug,category_id) VALUES(:slug,:id)'),dict(slug=first_slug,id=first))
            conn.execute(text('UPDATE categories SET is_visible=false WHERE id=:id'),dict(id=second))
        fresh,fresh_headers=settings()
        self.assertNotEqual(h['ETag'],fresh_headers['ETag'])
        self.assertIn({'label':'Новое название','path':'/catalog/'+renamed_slug},fresh['menu'])
        for slug in (first_slug,second_slug,old_slug,child_slug,hidden_slug): self.assertNotIn('/catalog/'+slug,[row['path'] for row in fresh['menu']])
        self.assertEqual(html_menu('/materials'),fresh['menu'])
        _,redirect=call('/catalog/'+first_slug,301);self.assertEqual(redirect['Location'],'/catalog/'+renamed_slug)
        configure([],footer)
        only_roots,_=settings()
        self.assertTrue(only_roots['menu']);self.assertTrue(all(r['path'].startswith('/catalog/') for r in only_roots['menu']))
        self.assertEqual(html_menu('/'),only_roots['menu'])

    def test_public_shell_uses_public_brand_footer_and_native_search(self):
        target=make_url(_DSN)
        self.assertEqual(target.host,'127.0.0.1');self.assertTrue(target.database.endswith('_test'))
        self.assertEqual(urlsplit(_ORIGIN).hostname,target.host)
        opener=build_opener(NoRedirect(),HTTPSHandler(context=ssl.create_default_context(cafile=os.environ['LOGOS_EDITOR_TEST_CERT'])))
        engine=create_engine(target);self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            saved=conn.execute(text('SELECT values FROM site_settings WHERE id=1')).scalar_one()
            changed=saved|{'site_name':'Библиотека <стенд>', 'wordmark':'Логос <стенд>', 'tagline':'Редакция & архив',
                           'footer_description':'Описание <стенд>', 'footer_title':'Подвал стенда', 'footer_credit':'Кредит стенда',
                           'contact_email':'fixture@example.invalid', 'menu':[], 'footer_menu':[{'label':'Все материалы','path':'/materials'}]}
            conn.execute(text('UPDATE site_settings SET values=CAST(:data AS jsonb) WHERE id=1'),{'data':json.dumps(changed)})
        from io import BytesIO
        from PIL import Image
        from sqlalchemy.orm import Session
        from components.editorial_media import prepare_editor_image,store_editor_image
        from components.site_settings import change_logo,read_settings
        logo_bytes=BytesIO();Image.new('RGB',(2,2)).save(logo_bytes,format='PNG')
        with Session(engine) as db,db.begin():
            self.assertIsNone(read_settings(db)['logo'])
            logo_id=store_editor_image(db,prepare_editor_image(logo_bytes.getvalue(),'image/png','shell-fixture.png'))['id']
            version=read_settings(db)['version']
            change_logo(db,{'expected_version':version,'asset_id':logo_id,'confirm_public':True,'alt':'Логотип стенда'})
            logo=read_settings(db,public=True)['logo_image']
        def restore():
            with engine.begin() as conn:
                conn.execute(text('DELETE FROM site_logo_snapshot WHERE site_id=1'))
                conn.execute(text('DELETE FROM media_assets WHERE id=:uid'),{'uid':logo_id})
                conn.execute(text('UPDATE site_settings SET values=CAST(:data AS jsonb), version=:version WHERE id=1'),{'data':json.dumps(saved),'version':version})
        self.addCleanup(restore)
        def read(path,status=200):
            try:r=opener.open(Request(_ORIGIN+path),timeout=7)
            except HTTPError as exc:r=exc
            with r:self.assertEqual(r.status,status);return r.read().decode(),r.headers
        for path in ('/','/catalog','/materials','/dictionary','/sources'):
            document,_=read(path)
            self.assertEqual(document.count('class="site-header"'),1)
            self.assertEqual(document.count('class="footer"'),1)
            self.assertEqual(document.count('class="site-shell public-prerender"'),1)
            self.assertEqual(document.count('aria-label="Основная навигация"'),1)
            self.assertIn('Логос &lt;стенд&gt;',document)
            self.assertIn('Редакция &amp; архив',document)
            self.assertEqual(document.count('class="site-header__brand-mark site-header__brand-image"'),1)
            self.assertIn('src="'+logo['url']+'" alt="Логотип стенда"',document)
            self.assertNotIn(logo_id,document)
            self.assertIn('Описание &lt;стенд&gt;',document)
            self.assertIn('mailto:fixture@example.invalid',document)
            self.assertIn('aria-label="Навигация внизу страницы"><a href="/materials">Все материалы</a></nav>',document)
            self.assertNotIn('Логос <стенд>',document)
            self.assertEqual(len(HeadData(document).canonical),1)
        home,_=read('/')
        self.assertIn('<form action="/materials" method="get">',home)
        self.assertIn('name="q"',home);self.assertIn('id="principles"',home)
        query,headers=read('/materials?q=fixture')
        self.assertEqual(headers['X-Robots-Tag'],'noindex, nofollow');self.assertIn('public-prerender',query)
        missing,headers=read('/nonexistent-public-fixture',404)
        self.assertEqual(headers['X-Robots-Tag'],'noindex, nofollow');self.assertNotIn('public-prerender',missing)

    def test_visible_category_description_is_complete_and_separate_from_seo(self):
        target=make_url(_DSN)
        self.assertEqual(target.host,'127.0.0.1')
        self.assertTrue(target.database.endswith('_test'))
        self.assertEqual(urlsplit(_ORIGIN).hostname,target.host)
        self.assertEqual(urlsplit(_ORIGIN).scheme,'https')
        engine=create_engine(target)
        self.addCleanup(engine.dispose)
        opener=build_opener(NoRedirect(),HTTPSHandler(context=ssl.create_default_context(cafile=os.environ['LOGOS_EDITOR_TEST_CERT'])))
        uid=uuid4(); slug='paragraphs-'+uid.hex
        # Plain editorial text, not markup: three paragraphs and a suffix
        # beyond the metadata limit; never copy real authored material.
        text_value='Первый абзац. '+('Синтетическое предложение. '*24)+'\n\nВторой абзац <script>NO_EXECUTE</script>.\n\nТретий абзац. Последнее слово.'
        self.assertGreater(len(text_value),500)
        seo='Отдельное краткое поисковое описание'
        with engine.begin() as conn:
            conn.execute(text('INSERT INTO categories(id,slug,title,description,seo_description,is_visible) VALUES(:id,:slug,:title,:body,:seo,true)'),
                         dict(id=uid,slug=slug,title='Рубрика стенда',body=text_value,seo=seo))
        def cleanup():
            with engine.begin() as conn:
                conn.execute(text('DELETE FROM categories WHERE id=:id'),dict(id=uid))
        self.addCleanup(cleanup)
        class Paragraph(HTMLParser):
            def __init__(self,body):
                super().__init__();self.active=False;self.values=[];self.feed(body)
            def handle_starttag(self,tag,attrs):
                if tag=='p' and 'category-description' in dict(attrs).get('class','').split():
                    self.active=True;self.values.append('')
            def handle_endtag(self,tag):
                if tag=='p':self.active=False
            def handle_data(self,value):
                if self.active:self.values[-1]+=value
        def call(path):
            with opener.open(Request(_ORIGIN+path),timeout=7) as res:
                self.assertEqual(res.status,200);return res.read().decode(),res.headers
        path='/catalog/'+slug
        def assert_page(path,expected_meta,noindex=False):
            body,h=call(path)
            with self.subTest(path=path,seo=expected_meta==seo):
                self.assertIn('Третий абзац. Последнее слово.',body)
                self.assertEqual(Paragraph(body).values,[text_value])
                self.assertNotIn('<script>NO_EXECUTE</script>',body)
                head=HeadData(body)
                self.assertEqual(head.canonical,[_ORIGIN+'/catalog/'+slug])
                self.assertEqual(head.meta['description'],expected_meta)
                self.assertEqual(head.meta['og:description'],expected_meta)
                self.assertEqual(json.loads(''.join(head.data))['description'],expected_meta)
                self.assertEqual(h.get('X-Robots-Tag'),'noindex, nofollow' if noindex else None)
        assert_page(path,seo)
        assert_page(path+'?q=fixture',seo,True)
        with engine.begin() as conn:
            conn.execute(text("UPDATE categories SET seo_description='' WHERE id=:id"),dict(id=uid))
        assert_page(path,text_value[:500])

    def test_real_canonical_statuses_prerender_and_index(self):
        target=make_url(_DSN)
        self.assertEqual(target.host,'127.0.0.1')
        self.assertTrue(target.database.endswith('_test'))
        self.assertEqual(urlsplit(_ORIGIN).hostname,target.host)
        self.assertEqual(urlsplit(_ORIGIN).scheme,'https')
        opener=build_opener(NoRedirect(),HTTPSHandler(context=ssl.create_default_context(cafile=os.environ['LOGOS_EDITOR_TEST_CERT'])))
        engine=create_engine(target)
        self.addCleanup(engine.dispose)
        marker=uuid4().hex; cat=uuid4(); hidden=uuid4(); author=uuid4(); draft_author=uuid4()
        category='history-'+marker; old='old-'+marker; hide='hidden-'+marker
        main='article-'+marker; pending='pending-'+marker; draft='draft-'+marker; detached='detached-'+marker
        ids=[uuid4() for _ in range(4)]
        title='Исследование </script><script>NEVER_EXECUTE</script>'
        metadata={'authors':[{'id':str(author),'name':'Автор контрольный','biography':'Биография контрольная'}], 'abstract':'Аннотация контрольная','keywords':['история','архив'], 'bibliography':[{'id':str(uuid4()),'description':'Проверенный источник','url':'https://example.test/scan','archive_reference':'Ф. 1, д. 2'}]}
        metadata['relationships']={'related_ids':[],'cycle_title':'','cycle_ids':[],'terms':[{'term':'Термин стенда','term_key':'термин стенда','definition':'Определение стенда'}],'genealogy':[],'labels':{}}
        info_slug='info-'+marker; private_info_slug='private-'+marker; info_id,private_info_id=uuid4(),uuid4()
        parallel = '<figure><figcaption>Пути стенда</figcaption><ol data-logos-block="flow-lanes"><li><strong>Первый</strong><ol data-logos-block="flow-lane"><li><b>↓</b> Альфа</li></ol></li><li><strong>Второй</strong><ol data-logos-block="flow-lane"><li>Бета</li></ol></li></ol></figure>'
        hidden_meta=metadata|{'authors':[{'id':str(draft_author),'name':'Секрет черновика','biography':'Не публиковать'}]}
        with engine.begin() as conn:
            for page_id,page_slug,visible in [(info_id,info_slug,True),(private_info_id,private_info_slug,False)]:
                conn.execute(text("INSERT INTO pages(id,slug,title,is_published) VALUES(:id,:slug,'Информация стенда',:visible)"),{'id':page_id,'slug':page_slug,'visible':visible})
                conn.execute(text("INSERT INTO page_blocks(id,page_id,block_type,settings,is_enabled) VALUES(:id,:page,'text',CAST(:settings AS jsonb),true)"),{'id':uuid4(),'page':page_id,'settings':json.dumps({'text':'Текст страницы стенда'})})
            conn.execute(text("INSERT INTO categories(id,slug,title,seo_title,seo_description,is_visible) VALUES(:id,:slug,'История','История — SEO','Описание SEO',true)"),{'id':cat,'slug':category})
            conn.execute(text("INSERT INTO categories(id,slug,title,is_visible) VALUES(:id,:slug,'Скрытая рубрика',false)"),{'id':hidden,'slug':hide})
            conn.execute(text('INSERT INTO category_slug_aliases(slug,category_id) VALUES(:slug,:id)'),{'slug':old,'id':cat})
            for i,slug,category_id,name,content,is_public,publish_expression,meta in [
                (0,main,cat,title,'<h2 id="section-one">Раздел</h2><p>Полный контрольный текст.</p><script>BODY_PRIVATE_SCRIPT</script><p><a data-logos-citation="true" href="https://example.test/first?x=1&amp;y=2" onclick="BAD_EVENT">Один источник</a><a href="https://example.test/second" data-logos-citation="true">Другой источник</a><a href="https://example.test/unmarked">Неразмеченная ссылка</a><a data-logos-citation="true" href="javascript:BAD_JS">Ссылка без перехода</a></p>'+parallel+full_scale_parallel(),True,'now()-interval \'1 day\'',metadata),
                (1,pending,cat,'БУДУЩИЙ МАТЕРИАЛ','<p>FUTURE_SECRET</p>',True,'now()+interval \'1 day\'',hidden_meta),
                (2,draft,cat,'ЗАКРЫТЫЙ МАТЕРИАЛ','<p>DRAFT_SECRET</p>',False,'null',hidden_meta),
                (3,detached,hidden,'Материал скрытой рубрики','<p>Публичный текст</p>',True,'now()-interval \'1 day\'',None),
            ]:
                conn.execute(text(f'''INSERT INTO publications(id,slug,title,content,source_type,category_id,draft_category_id,is_published,published_at,editorial_metadata)
                    VALUES(:id,:slug,:title,:content,'article',:cat,:cat,:public,{publish_expression},CAST(:meta AS jsonb))'''),{'id':ids[i],'slug':slug,'title':name,'content':content,'cat':category_id,'public':is_public,'meta':json.dumps(meta) if meta else None})
        def cleanup():
            with engine.begin() as conn:
                conn.execute(text("DELETE FROM pages WHERE id IN (:first,:second)"),{"first":info_id,"second":private_info_id})
                for uid in ids: conn.execute(text('DELETE FROM publications WHERE id=:id'),{'id':uid})
                conn.execute(text('DELETE FROM category_slug_aliases WHERE category_id=:id'),{'id':cat})
                for uid in (cat,hidden): conn.execute(text('DELETE FROM categories WHERE id=:id'),{'id':uid})
        self.addCleanup(cleanup)
        def call(path,status,method='GET',headers=None):
            try:
                result=opener.open(Request(_ORIGIN+path,method=method,headers=headers or {}),timeout=7)
            except HTTPError as exc: result=exc
            with result:
                body=result.read();self.assertEqual(result.status,status,body[:300]);return body,result.headers
        canonical=f'/catalog/{category}/{main}'
        body,headers=call(canonical,200)
        self.assertIn('text/html',headers['Content-Type'])
        self.assertIsNone(headers.get('X-Robots-Tag'))
        document=body.decode();head=HeadData(document)
        self.assertEqual(head.canonical,[_ORIGIN+canonical])
        self.assertEqual(head.meta['og:url'],_ORIGIN+canonical)
        self.assertEqual(head.meta['og:type'],'article')
        self.assertEqual(head.meta['description'],'Аннотация контрольная')
        self.assertNotIn('<script>NEVER_EXECUTE',document)
        self.assertNotIn('BODY_PRIVATE_SCRIPT',document)
        self.assertNotIn('DRAFT_SECRET',document)
        self.assertIn('Полный контрольный текст.',document)
        self.assertIn('<a href="https://example.test/first?x=1&amp;y=2" data-logos-citation="true" rel="noopener noreferrer">Один источник</a>',document)
        self.assertIn('<a href="https://example.test/second" data-logos-citation="true" rel="noopener noreferrer">Другой источник</a>',document)
        self.assertNotIn('https://example.test/unmarked',document);self.assertNotIn('BAD_EVENT',document);self.assertNotIn('BAD_JS',document)
        api_body,_=call('/api/public/v1/sites/logos/publications/'+main,200)
        reading=json.loads(api_body)['item']['content']
        self.assertIn('data-logos-citation="true" rel="noopener noreferrer">Один источник</a>',reading)
        self.assertIn('data-logos-citation="true" rel="noopener noreferrer">Другой источник</a>',reading)
        self.assertNotIn('https://example.test/unmarked',reading);self.assertNotIn('BAD_EVENT',reading);self.assertNotIn('BAD_JS',reading)

        expected_parallel=parallel.replace('data-logos-block="flow-lanes"','data-logos-block="flow-lanes" role="list"').replace('data-logos-block="flow-lane"','data-logos-block="flow-lane" role="list"')
        self.assertIn(expected_parallel,document);self.assertIn(expected_parallel,reading)
        self.assertIn(full_scale_parallel(role=True),document);self.assertIn(full_scale_parallel(role=True),reading)
        self.assertIn('logos-section-section-one',document)
        self.assertIn('Проверенный источник',document)
        ld=json.loads(''.join(head.data))
        self.assertEqual(ld['headline'],title)
        self.assertEqual(ld['author'][0]['url'],_ORIGIN+'/authors/'+str(author))
        self.assertEqual(ld['url'],_ORIGIN+canonical)
        self.assertNotIn('image',ld)  # No invented cover.
        self.assertNotIn('dateModified',ld)  # No unverified edition date.
        head_body,head_headers=call(canonical,200,'HEAD')
        self.assertEqual(head_body,b'')
        self.assertEqual(head_headers['Content-Length'],headers['Content-Length'])
        # Host header does not choose canonical origin or redirect destination.
        spoof,_=call(canonical,200,headers={'Host':'untrusted.example.test'})
        self.assertEqual(HeadData(spoof.decode()).canonical,[_ORIGIN+canonical])
        for path in (f'/lecture/{old}/{main}',f'/catalog/{old}/{main}',f'/catalog/wrong/{main}',canonical+'/'):
            _,red=call(path,301);self.assertEqual(red['Location'],canonical)
        _,red=call('/lecture/'+old+'/'+main,301,'HEAD');self.assertEqual(red['Location'],canonical)
        _,red=call('/lecture',301);self.assertEqual(red['Location'],'/catalog')
        _,red=call('/lecture/'+old+'?page=2',301);self.assertEqual(red['Location'],'/catalog/'+category+'?page=2')
        _,red=call('/catalog/'+old,301);self.assertEqual(red['Location'],'/catalog/'+category)
        _,red=call('/catalog/'+hide+'/'+detached,301);self.assertEqual(red['Location'],'/catalog/materials/'+detached)
        call('/catalog/materials/'+detached,200)
        for missing in ('/nothing-here','/catalog/'+hide,'/catalog/no-category','/catalog/'+category+'/'+draft,'/lecture/'+category+'/'+pending,'/authors/'+str(draft_author)):
            body,h=call(missing,404);self.assertEqual(h['X-Robots-Tag'],'noindex, nofollow');self.assertIn('Страница не найдена',body.decode());self.assertEqual(HeadData(body.decode()).canonical,[])
        for path in ('/','/catalog','/materials','/catalog/'+category,'/authors/'+str(author)):
            body,h=call(path,200);self.assertEqual(len(HeadData(body.decode()).canonical),1)
            self.assertNotIn('ЗАКРЫТЫЙ МАТЕРИАЛ',body.decode())
        author_body,_=call('/authors/'+str(author),200);self.assertIn('Биография контрольная',author_body.decode())
        category_body,_=call('/catalog/'+category,200);self.assertIn('История — SEO',category_body.decode())
        _,h=call('/materials?q=история'.replace('история','%D0%B8%D1%81%D1%82%D0%BE%D1%80%D0%B8%D1%8F'),200);self.assertEqual(h['X-Robots-Tag'],'noindex, nofollow')
        call('/materials?page=99999',400)
        call('/catalog/'+category+'?page=2',404)
        info,h=call('/info/'+info_slug,200)
        self.assertIn('Текст страницы стенда',info.decode())
        call('/info/'+private_info_slug,404)
        dictionary,h=call('/dictionary',200)
        self.assertIn('Термин стенда',dictionary.decode())
        self.assertIn(canonical,dictionary.decode())
        sitemap,h=call('/sitemap.xml',200)
        self.assertIn('application/xml',h['Content-Type'])
        root=ET.fromstring(sitemap);ns={'x':'http://www.sitemaps.org/schemas/sitemap/0.9'}
        locations=[node.text for node in root.findall('x:url/x:loc',ns)]
        self.assertEqual(len(locations),len(set(locations)))
        for path in ('/','/catalog','/materials','/catalog/'+category,canonical,'/catalog/materials/'+detached,'/authors/'+str(author)):
            self.assertIn(_ORIGIN+path,locations)
        self.assertIn(_ORIGIN+'/info/'+info_slug,locations)
        self.assertIn(_ORIGIN+'/dictionary',locations)
        self.assertNotIn(_ORIGIN+'/info/'+private_info_slug,locations)
        for value in (draft,pending,hide,old,str(draft_author)):
            self.assertFalse(any(value in path for path in locations))
        rob,_=call('/robots.txt',200);self.assertIn(('Sitemap: '+_ORIGIN+'/sitemap.xml').encode(),rob);self.assertIn(b'Disallow: /editor',rob)
        editor,h=call('/editor',200);self.assertEqual(h['X-Robots-Tag'],'noindex, nofollow');self.assertNotIn('DRAFT_SECRET',editor.decode())
        response,h=call('/api/public/v1/sites/logos/publications/'+main,200);self.assertEqual(h['X-JSInt-Public-API'],'jsint-public-v1');self.assertEqual(json.loads(response)['item']['title'],title)
        call('/api/public/v1/sites/logos/publications/'+draft,404)
        call('/api/unknown',404)
        with engine.begin() as conn:
            conn.execute(text('UPDATE publications SET is_published=false WHERE id=:id'),{'id':ids[0]})
        call(canonical,404);call('/authors/'+str(author),404)
        sitemap,_=call('/sitemap.xml',200);self.assertNotIn(main.encode(),sitemap);self.assertNotIn(str(author).encode(),sitemap)

    def test_child_rubric_landing_direct_articles_visibility_and_stable_leaf(self):
        target=make_url(_DSN)
        self.assertEqual((target.host,urlsplit(_ORIGIN).hostname,urlsplit(_ORIGIN).scheme),('127.0.0.1','127.0.0.1','https'))
        self.assertTrue(target.database.endswith('_test'))
        engine=create_engine(target);self.addCleanup(engine.dispose)
        opener=build_opener(NoRedirect(),HTTPSHandler(context=ssl.create_default_context(cafile=os.environ['LOGOS_EDITOR_TEST_CERT'])))
        mark=uuid4().hex;names=['root','child','leaf','peer','hidden','privatechild','privateleaf']
        ids={name:uuid4() for name in names};slugs={name:name+'-'+mark for name in names}
        pubs={name:uuid4() for name in ('child','leaf','privateleaf')}
        articles={name:'article-'+uid.hex for name,uid in pubs.items()}
        alias='alias-'+mark
        with engine.begin() as conn:
            for name,parent,visible,order,title in [
                ('root',None,True,0,'Богословие стенда'),
                ('child','root',True,10,'Церковная история'),
                ('leaf',None,True,0,'История Древней Церкви'),
                ('peer','root',True,20,'Догматика <стенд>'),
                ('hidden','root',False,0,'Назначение закрыто'),
                ('privatechild','hidden',True,0,'Скрытый потомок'),
                ('privateleaf','privatechild',True,0,'Скрытая третья ступень'),
            ]:
                conn.execute(text('INSERT INTO categories(id,slug,title,parent_id,is_visible,sort_order) VALUES(:id,:slug,:title,:parent,:visible,:order)'),
                    dict(id=ids[name],slug=slugs[name],title=title,parent=ids[parent] if parent else None,visible=visible,order=order))
            conn.execute(text('INSERT INTO category_slug_aliases(slug,category_id) VALUES(:slug,:id)'),dict(slug=alias,id=ids['privateleaf']))
            for name,uid in pubs.items():
                conn.execute(text("""INSERT INTO publications(id,slug,title,content,source_type,category_id,draft_category_id,is_published,published_at)
                    VALUES(:id,:slug,:title,'<p>Публичный текст стенда</p>','article',:cat,:cat,true,'2020-05-12T12:00:00Z')"""),
                    dict(id=uid,slug=articles[name],title='Материал '+name,cat=ids[name]))
        def cleanup():
            with engine.begin() as conn:
                conn.execute(text('DELETE FROM publications WHERE id=ANY(:ids)'),{'ids':list(pubs.values())})
                conn.execute(text('DELETE FROM category_slug_aliases WHERE category_id=:id'),{'id':ids['privateleaf']})
                for name in reversed(names):
                    conn.execute(text('DELETE FROM categories WHERE id=:id'),{'id':ids[name]})
        self.addCleanup(cleanup)
        def call(path,status=200,method='GET'):
            try:r=opener.open(Request(_ORIGIN+path,method=method),timeout=7)
            except HTTPError as exc:r=exc
            with r:
                body=r.read();self.assertEqual(r.status,status,body[:300]);return body,r.headers
        def json_get(path,status=200):return json.loads(call('/api/public/v1/sites/logos'+path,status)[0])
        def path(name):return '/catalog/'+slugs[name]
        def article(name):return path(name)+'/'+articles[name]
        canonical=_ORIGIN+article('leaf')
        self.assertEqual(HeadData(call(article('leaf'))[0].decode()).canonical,[canonical])
        # Moving a leaf to level three changes only navigation, not its public URL.
        with engine.begin() as conn:
            conn.execute(text('UPDATE categories SET parent_id=:parent WHERE id=:id'),dict(parent=ids['child'],id=ids['leaf']))
        self.assertEqual(HeadData(call(article('leaf'))[0].decode()).canonical,[canonical])
        root=json_get('/categories/'+slugs['root'])
        self.assertEqual([x['slug'] for x in root['children']],[slugs['child'],slugs['peer']])
        sub=json_get('/categories/'+slugs['child'])
        self.assertEqual([x['slug'] for x in sub['children']],[slugs['leaf']])
        self.assertEqual(json_get('/categories/'+slugs['leaf'])['children'],[])
        items=json_get('/categories')['items']
        for name in ('hidden','privatechild','privateleaf'):
            self.assertNotIn(slugs[name],[x['slug'] for x in items])
            json_get('/categories/'+slugs[name],404);call(path(name),404)
            self.assertEqual(json_get('/publications?category='+slugs[name])['pagination']['total'],0)
        json_get('/categories/'+alias,404);call('/catalog/'+alias,404)
        self.assertEqual(json_get('/publications?category='+alias)['items'],[])
        # Category listings continue to include only their own primary or
        # secondary articles, never silently aggregate all descendants.
        self.assertEqual(json_get('/publications?category='+slugs['root'])['items'],[])
        for name in ('child','leaf'):
            direct=json_get('/publications?category='+slugs[name])
            self.assertEqual([x['slug'] for x in direct['items']],[articles[name]])
        root_html=call(path('root'))[0].decode()
        self.assertIn('id="rubric-children-title">Подрубрики',root_html)
        self.assertIn('href="'+path('child')+'"',root_html)
        self.assertIn('Догматика &lt;стенд&gt;',root_html)
        self.assertNotIn('href="'+path('leaf')+'"',root_html)
        self.assertNotIn('Опубликованных материалов пока нет.',root_html)
        self.assertNotIn('class="publication-list__filters"',root_html)
        sub_html=call(path('child'))[0].decode()
        self.assertLess(sub_html.index('class="rubric-children"'),sub_html.index('class="publication-list__filters"'))
        self.assertIn('href="'+path('leaf')+'"',sub_html)
        self.assertIn('href="'+article('child')+'"',sub_html)
        self.assertNotIn('href="'+article('leaf')+'"',sub_html)
        self.assertIn('method="get" action="'+path('child')+'"',sub_html)
        self.assertIn('type="date" name="from"',sub_html)
        filtered,headers=call(path('child')+'?from=2021-01-01&to=2021-01-02')
        self.assertEqual(headers['X-Robots-Tag'],'noindex, nofollow')
        filtered=filtered.decode()
        self.assertIn('class="publication-period" open',filtered)
        self.assertIn('value="2021-01-01"',filtered)
        self.assertIn('Материалы не найдены.',filtered)
        self.assertIn('href="'+path('leaf')+'"',filtered)
        self.assertNotIn('href="'+article('child')+'"',filtered)
        self.assertIn('href="'+path('child')+'">Сбросить даты',filtered)
        call(path('child')+'?page=2',404)
        # Published text remains public without exposing the hidden rubric.
        item=json_get('/publications/'+articles['privateleaf'])['item']
        self.assertIsNone(item['category'])
        self.assertNotIn(slugs['privateleaf'],json.dumps(item))
        _,headers=call(article('privateleaf'),301)
        self.assertEqual(headers['Location'],'/catalog/materials/'+articles['privateleaf'])
        sitemap=call('/sitemap.xml')[0].decode()
        self.assertIn(canonical,sitemap)
        for name in ('root','child','leaf','peer'):
            self.assertIn(_ORIGIN+path(name),sitemap)
        for name in ('hidden','privatechild','privateleaf'):
            self.assertNotIn(_ORIGIN+path(name),sitemap)
        self.assertNotIn('/catalog/'+alias,sitemap)
        from components.editorial_relationships import public_targets
        with engine.connect() as conn:
            rows=public_targets(conn,[str(pubs['leaf']),str(pubs['privateleaf'])])
            self.assertEqual([r['category_slug'] for r in rows],[slugs['leaf'],'materials'])
