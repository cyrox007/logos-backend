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
        hidden_meta=metadata|{'authors':[{'id':str(draft_author),'name':'Секрет черновика','biography':'Не публиковать'}]}
        with engine.begin() as conn:
            for page_id,page_slug,visible in [(info_id,info_slug,True),(private_info_id,private_info_slug,False)]:
                conn.execute(text("INSERT INTO pages(id,slug,title,is_published) VALUES(:id,:slug,'Информация стенда',:visible)"),{'id':page_id,'slug':page_slug,'visible':visible})
                conn.execute(text("INSERT INTO page_blocks(id,page_id,block_type,settings,is_enabled) VALUES(:id,:page,'text',CAST(:settings AS jsonb),true)"),{'id':uuid4(),'page':page_id,'settings':json.dumps({'text':'Текст страницы стенда'})})
            conn.execute(text("INSERT INTO categories(id,slug,title,seo_title,seo_description,is_visible) VALUES(:id,:slug,'История','История — SEO','Описание SEO',true)"),{'id':cat,'slug':category})
            conn.execute(text("INSERT INTO categories(id,slug,title,is_visible) VALUES(:id,:slug,'Скрытая рубрика',false)"),{'id':hidden,'slug':hide})
            conn.execute(text('INSERT INTO category_slug_aliases(slug,category_id) VALUES(:slug,:id)'),{'slug':old,'id':cat})
            for i,slug,category_id,name,content,is_public,publish_expression,meta in [
                (0,main,cat,title,'<h2 id="section-one">Раздел</h2><p>Полный контрольный текст.</p><script>BODY_PRIVATE_SCRIPT</script>',True,'now()-interval \'1 day\'',metadata),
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
