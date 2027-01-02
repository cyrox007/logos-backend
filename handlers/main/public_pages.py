"""Optional same-origin Vue build host and read-only public HTML pre-render.

The JSON API remains authoritative for visibility and the reading HTML sanitizer.
This module never reads editor sessions, drafts, or private source files.
"""
from html import escape
from html.parser import HTMLParser
import json
from pathlib import Path
import re
from urllib.parse import quote, urlencode, urlsplit
from xml.etree import ElementTree as ET

from fastapi import Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func, literal_column, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import SQLAlchemyError

from components.editorial_drafts import CATEGORY
from components.editor_entry import DEFAULT_EDITOR_ENTRY, validate_editor_entry, entry_candidate
from components.editor_entry_settings import current_entry, EntryUnavailable
from database import Database
from handlers.main import handlers as api
from settings import config

TITLE = 'Православие и Логос — православная библиотека'
DESCRIPTION = 'Священное Писание, святоотеческие толкования, богослужение и история Православной Церкви.'
PAGE_SIZE = 24
SITEMAP_LIMIT = 50_000
SITEMAP_NS = 'http://www.sitemaps.org/schemas/sitemap/0.9'
_MOUNT = re.compile(r'<div\s+id=(?:"app"|\'app\'|app)\s*>\s*</div>', re.I)
_HEAD_DESCRIPTION = re.compile(r'<meta\s+[^>]*\bname=(?:"description"|\'description\'|description)(?=\s|/?>)[^>]*>', re.I)
_HEAD_TITLE = re.compile(r'<title>.*?</title>', re.I | re.S)
_NOSCRIPT = re.compile(r'<noscript>.*?</noscript>', re.I | re.S)


def site_origin():
    p = urlsplit(config.SITE_URL)
    if p.scheme not in {'http','https'} or not p.hostname or p.username or p.password or p.path or p.query or p.fragment:
        raise ValueError('LOGOS frontend origin must be a configured HTTP(S) origin')
    default = 443 if p.scheme == 'https' else 80
    host = '[' + p.hostname + ']' if ':' in p.hostname else p.hostname
    return p.scheme + '://' + host + (f':{p.port}' if p.port and p.port != default else '')


def segment(value):
    if not isinstance(value, str) or not value or value in {'.','..'} or '/' in value or '\\' in value or any(ord(c)<32 for c in value):
        raise ValueError('Invalid public path segment')
    return quote(value, safe='')


def category_path(slug):
    return '/catalog/' + segment(slug)


def article_path(item):
    return category_path((item.get('category') or {}).get('slug') or 'materials') + '/' + segment(item['slug'])


def author_path(uid):
    return '/authors/' + segment(uid)


def _call(handler, *args, **params):
    # No conditional, host, cookie, origin or authorization headers are copied from the caller.
    request = Request({'type':'http','method':'GET','headers':[], 'query_string':urlencode(params).encode('ascii')})
    response = handler(request, *args)
    return response.status_code, json.loads(response.body)


def _plain(value, limit=500):
    return str(value or '').strip()[:limit]


def _meta(name, value, attr='name'):
    return f'<meta {attr}="{escape(name, quote=True)}" content="{escape(str(value), quote=True)}">'


def _json_script(payload):
    raw = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).replace('<','\\u003c').replace('>','\\u003e').replace('&','\\u0026')
    return '<script type="application/ld+json" data-logos-seo="page">' + raw + '</script>'


def _profile(article):
    return (article.get('data') or {}).get('data') or {}


def _link(path, label):
    return f'<a href="{escape(path, quote=True)}">{escape(str(label))}</a>'


def _header(content):
    return '<main class="container"><nav class="breadcrumbs" aria-label="Навигация">' + ' | '.join((_link('/', 'Главная'), _link('/catalog','Каталог знаний'),_link('/materials','Все материалы'))) + '</nav>' + content + '</main>'


def _cards(items):
    return '<ul class="publication-list__items">' + ''.join('<li><h2>'+_link(article_path(item),item['title'])+'</h2>' + ('<p>'+escape(item['excerpt'])+'</p>' if item.get('excerpt') else '')+'</li>' for item in items) + '</ul>' if items else '<p>Опубликованных материалов пока нет.</p>'


def _categories(items):
    return '<ul>' + ''.join('<li>'+_link(category_path(item['slug']),item['title'])+'</li>' for item in items) + '</ul>'


def _child_rubrics(items):
    if not items:
        return ''
    cards = ''.join(
        '<li><a class="rubric-folder" href="' + escape(category_path(item['slug']), quote=True) +
        '"><span class="rubric-folder__mark" aria-hidden="true"></span><span class="rubric-folder__title">' +
        escape(item['title']) + '</span><span class="rubric-folder__arrow" aria-hidden="true">→</span></a></li>'
        for item in items)
    return '<section class="rubric-children" aria-labelledby="rubric-children-title"><h2 id="rubric-children-title">Подрубрики</h2><ul class="rubric-children__list">'+cards+'</ul></section>'


def _material_filters(root, query, start, end, origin):
    """Native GET controls usable without Vue; all values are escaped."""
    action = escape(root, quote=True)
    def field(name, value, kind='hidden', bound=None):
        limit = (' '+bound[0]+'="'+escape(bound[1], quote=True)+'"') if bound and bound[1] else ''
        return '<input type="'+kind+'" name="'+name+'" value="'+escape(value, quote=True)+'"'+limit+'>'
    def hidden(name, value):
        return field(name, value) if value else ''
    remaining = {key:value for key,value in {'q':query, 'origin':origin}.items() if value}
    reset = root + ('?' + urlencode(remaining) if remaining else '')
    date_form = (
        '<details class="publication-period"' + (' open' if start or end else '') +
        '><summary>Период</summary><form method="get" action="'+action+'" class="publication-period__fields">' +
        hidden('q', query) + hidden('origin', origin) +
        '<label>С '+field('from', start, 'date', ('max', end))+'</label><label>По '+field('to', end, 'date', ('min', start))+'</label>' +
        '<button type="submit" class="button button--outline">Применить даты</button>' +
        ('<a class="text-link" href="'+escape(reset, quote=True)+'">Сбросить даты</a>' if start or end else '') +
        '</form></details>')
    search_form = ('<form method="get" action="'+action+'" class="publication-filter-search">' +
        hidden('from', start) + hidden('to', end) + hidden('origin', origin) +
        '<div class="search-field"><span aria-hidden="true">⌕</span><input type="search" name="q" value="'+
        escape(query, quote=True)+'" placeholder="Поиск по материалам..." aria-label="Поиск по материалам"></div>' +
        '<button type="submit" class="button button--outline">Найти</button></form>')
    return '<div class="publication-list__filters">'+search_form+date_form+'</div>'


def _edition(article):
    return article.get('edition_published_at')


def _cover(article, origin):
    cover = article.get('cover_image')
    if not isinstance(cover,dict) or not isinstance(cover.get('url'),str):
        return None
    url=cover['url']
    # Only the existing same-origin approved public media copies can become OG images.
    uuid=r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'
    match=re.fullmatch(r'/api/public/v1/sites/logos/publications/('+uuid+r')/images/'+uuid,url)
    if not match or match[1] != article.get('id'):
        return None
    return origin+url


_UUID = r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}'
_PUBLIC_READING_IMAGE = re.compile(
    r'/api/public/v1/sites/logos/(?:publications/' + _UUID +
    r'/images|categories/' + _UUID + r'/cover)/' + _UUID
)


class _ReadingImageLinks(HTMLParser):
    """Add native links to the already-sanitized public HTML, without reserializing it."""

    def __init__(self, content):
        super().__init__(convert_charrefs=False)
        self.offsets = [0]
        self.offsets.extend(match.end() for match in re.finditer(r'\n', content))
        self.links = 0
        self.edits = []
        self.feed(content)
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag == 'a':
            self.links += 1
        if tag != 'img' or self.links:
            return
        src = [value for name, value in attrs if name == 'src']
        if len(src) != 1 or not src[0] or not _PUBLIC_READING_IMAGE.fullmatch(src[0]):
            return
        alt = next((value for name, value in attrs if name == 'alt'), None)
        label = 'Открыть изображение' + (': ' + alt if alt else '')
        line, column = self.getpos()
        start = self.offsets[line - 1] + column
        end = start + len(self.get_starttag_text())
        self.edits.append((start, end,
            '<a class="article-image-zoom" href="' + escape(src[0], quote=True) +
            '" aria-label="' + escape(label, quote=True) + '">'))

    def handle_endtag(self, tag):
        if tag == 'a' and self.links:
            self.links -= 1


def _reading_image_links(content):
    # SSR only: no changes to the authoritative API, saved HTML or existing links.
    for start, end, opening in reversed(_ReadingImageLinks(content).edits):
        content = content[:start] + opening + content[start:end] + '</a>' + content[end:]
    return content


def _article(article, origin):
    profile = _profile(article)
    authors = profile.get('authors') or []
    author_text = ', '.join(_link(author_path(a['id']),a['name']) for a in authors)
    bibliography = profile.get('bibliography') or []
    items = []
    for item in bibliography:
        text = escape(item['description'])
        if item.get('archive_reference'):
            text += ' — ' + escape(item['archive_reference'])
        if item.get('url'):
            # Same validated HTTP(S) archive reference as the public API; never fetch it.
            from components.editorial_metadata import safe_url
            try:
                url = safe_url(item['url'])
            except ValueError:
                url = ''
            if url:
                text += ' ' + _link(url,'Документ')
        items.append('<li>'+text+'</li>')
    citation = ' '.join(filter(None,[', '.join(a['name'] for a in authors),article['title']+' // Православие и Логос.',
        'Опубликовано: '+article['published_at'][:10]+'.' if article.get('published_at') else '',
        'Редакция: '+article['edition_published_at'][:10]+'.' if article.get('edition_published_at') else '',origin+article_path(article)]))
    body = '<article class="article-sheet"><header class="article-sheet__header"><h1>'+escape(article['title'])+'</h1>'
    if author_text:
        body += '<p>Авторы: '+author_text+'</p>'
    if article.get('categories'):
        body += '<p>Рубрики: '+', '.join(_link('/catalog/'+segment(cat['slug']),cat['title']) for cat in article['categories'])+'</p>'
    classification=profile.get('classification') or {}
    if classification.get('publication_type'):
        body += '<p>Тип: '+escape(classification['publication_type']['name'])+'</p>'
    if classification.get('origin') in ('author','archive'):
        body += '<p>Происхождение: '+('Авторская работа' if classification['origin']=='author' else 'Архивный материал')+'</p>'
    origin_source=next((row for row in profile.get('bibliography',[]) if isinstance(row,dict) and row.get('id')==classification.get('origin_source_id')),None) if classification.get('origin_source_id') else None
    if origin_source:
        body+='<p>Источник происхождения: '+_link('/sources/'+segment(origin_source['id']),origin_source.get('work_title') or origin_source['description'])+'</p>'
    if classification.get('checked_on'):
        body += '<p>Проверено: <time datetime="'+escape(classification['checked_on'],quote=True)+'">'+escape(classification['checked_on'])+'</time></p>'
    if profile.get('abstract'):
        body += '<p>'+escape(profile['abstract'])+'</p>'
    if profile.get('keywords'):
        body += '<p>'+escape(', '.join(profile['keywords']))+'</p>'
    if article.get('published_at'):
        body += '<p>Опубликовано: <time datetime="'+escape(article['published_at'],quote=True)+'">'+escape(article['published_at'][:10])+'</time></p>'
    version=article.get('published_version')
    pdf_path='/api/public/v1/sites/logos/publications/'+segment(article['slug'])+'/pdf'+('?'+urlencode({'expected_version':version}) if version is not None else '')
    body += '<p class="article-export-actions">'+_link(pdf_path,'Скачать PDF')+'</p></header>'
    if _cover(article,origin):
        body += '<figure><img src="'+escape(article['cover_image']['url'],quote=True)+'" alt="'+escape(str(article['cover_image'].get('alt') or ''),quote=True)+'"></figure>'
    reading=article.get('reading_context') or {}
    if reading.get('spoiler_warning'):
        body+='<p role="note"><strong>Внимание: материал содержит спойлеры.</strong></p>'
    if reading.get('works'):
        body+='<p>Произведения: '+', '.join(_link('/works/'+segment(row['id']),row['title']) for row in reading['works'])+'</p>'
    body += '<div class="article-sheet__reading"><div class="article-sheet__content">'+_reading_image_links(article['content'])+'</div></div>'
    if reading.get('scripture'):
        body+='<section><h2>Библейские ссылки</h2>'
        for row in reading['scripture']:
            caption=escape(row['reference'])+(' — '+escape(row['translation']) if row['translation'] else '')
            source=_link('/sources/'+segment(row['source_id']),'Источник') if row.get('source_id') else ''
            if row.get('verified') and row.get('excerpt'):
                body+='<details><summary>'+caption+'</summary><blockquote>'+escape(row['excerpt'])+'</blockquote>'+source+'</details>'
            else:body+='<p>'+caption+' '+source+'</p>'
        body+='</section>'
    if reading.get('patristic'):
        body+='<section><h2>Святоотеческие ссылки</h2><ul>'
        sources={row['id']:row for row in profile.get('bibliography',[])}
        for row in reading['patristic']:
            source=sources.get(row['source_id']) or {}
            body+='<li>'+_link('/sources/'+segment(row['source_id']),source.get('work_title') or source.get('description') or 'Источник')+' — '+escape(row['locator'])+' ('+('цитата' if row['mode']=='quote' else 'пересказ')+')</li>'
        body+='</ul></section>'
    if reading.get('attachments'):
        body+='<section><h2>Приложения</h2><ul>'+''.join('<li>'+_link('/api/public/v1/sites/logos/publications/'+segment(article['slug'])+'/attachments/'+segment(row['asset_id']),row['name'])+' — '+escape(row['description'])+' ('+escape(row['mime_type'])+', '+str(row['size_bytes'])+' Б)</li>' for row in reading['attachments'])+'</ul></section>'
    if items:
        body += '<section class="article-sheet__bibliography"><h2>Источники и литература</h2><ol>'+''.join(items)+'</ol></section>'
    relations=article.get('relationships') or {}
    for heading,rows in [('Связанные материалы',relations.get('related_materials') or []),((relations.get('cycle') or {}).get('title') or 'Цикл',(relations.get('cycle') or {}).get('items') or [])]:
        if rows:
            body+='<section><h2>'+escape(heading)+'</h2><ol>'+''.join('<li>'+_link(article_path({'slug':row['slug'],'category':{'slug':row['category_slug']}}),row['title'])+'</li>' for row in rows)+'</ol></section>'
    for collection in article.get('collections',[]):
        body+='<section><h2>'+_link('/projects/'+segment(collection['slug']),collection['title'])+'</h2>'
        for key,label in [('previous','← Предыдущая глава'),('next','Следующая глава →')]:
            row=collection.get(key)
            if row:
                body+='<p>'+_link(article_path({'slug':row['slug'],'category':{'slug':row['category_slug']}}),label+': '+row['title'])+'</p>'
        body+='</section>'
    if relations.get('terms'):
        body+='<section><h2>Словарные термины</h2><dl>'+''.join('<dt>'+escape(row['term'])+'</dt><dd>'+escape(row['definition'])+'</dd>' for row in relations['terms'])+'</dl></section>'
    if relations.get('genealogy'):
        body+='<section><h2>Церковная генеалогия</h2><ul>'+''.join('<li>'+_link(row['url'],row['label'])+'</li>' for row in relations['genealogy'])+'</ul></section>'
    return _header(body+'<section class="article-sheet__bibliography"><h2>Как цитировать материал</h2><p>'+escape(citation)+'</p></section></article>')


class PublicPageHost:
    def __init__(self, dist, editor_enabled=False, editor_path=DEFAULT_EDITOR_ENTRY):
        path=Path(dist)
        if not path.is_absolute():
            raise ValueError('LOGOS_FRONTEND_DIST must be an absolute release directory')
        self.dist = path.resolve(strict=True)
        self.template = (self.dist/'index.html').read_text(encoding='utf-8')
        if len(_MOUNT.findall(self.template)) != 1 or len(re.findall(r'</head>', self.template, re.I)) != 1:
            raise ValueError('Expected the existing built Vue index.html with exactly one app mount and head')
        self.template = _NOSCRIPT.sub('', _HEAD_DESCRIPTION.sub('', _HEAD_TITLE.sub('', self.template)))
        self.origin = site_origin()
        self.editor_enabled = editor_enabled
        self.editor_path = validate_editor_entry(editor_path)

    def render(self, request, *, title, body, description='', path=None, kind='website', structured=None, cover=None, cover_alt=None, status=200, noindex=False, editor_entry=False, editor_entry_path=None, navigation_settings=None):
        noindex = noindex or status != 200
        head = '<title>'+escape(title)+'</title>'+_meta('description', description)+_meta('logos-canonical-origin',self.origin)
        if noindex:
            head += _meta('robots','noindex, nofollow')
        # The editor bundle can safely reject old/unknown paths even on its own HTML 404.
        # The configured entry is exposed only in the actual editor shell, never public pages.
        if self.editor_enabled:
            head += _meta('logos-editor-entry-path', (editor_entry_path or self.editor_path) if editor_entry else '')
        if path is not None and status==200:
            url = self.origin + path
            head += '<link rel="canonical" href="'+escape(url,quote=True)+'">'
            for key, value in {'og:type':kind,'og:site_name':'Logos','og:title':title,'og:description':description,'og:url':url}.items():
                head += _meta(key,value,'property')
            if cover:
                head += _meta('og:image',cover,'property')
                if cover_alt:
                    head += _meta('og:image:alt',cover_alt,'property')
            if structured:
                head += _json_script({'@context':'https://schema.org',**structured,'url':url})
        # Only successful public documents receive the same menu as SiteHeader.
        # Vue replaces this pre-render inside #app rather than adding a second nav.
        if path is not None and status==200 and not editor_entry:
            if navigation_settings is None:
                settings_status, settings_result = _call(api.get_public_settings)
                navigation_settings = settings_result['settings'] if settings_status==200 else {}
            from handlers.main.public_shell import public_shell
            body = public_shell(body, navigation_settings, path)
        html = re.sub(r'</head>',lambda _:head+'</head>',self.template,count=1,flags=re.I)
        html = _MOUNT.sub(lambda _:'<div id="app">'+body+'</div>',html,count=1)
        headers={'Cache-Control':'no-store' if noindex else 'no-cache','X-Content-Type-Options':'nosniff'}
        if noindex:
            headers['X-Robots-Tag']='noindex, nofollow'
        response=HTMLResponse(html,status_code=status,headers=headers)
        if request.method=='HEAD':
            return Response(status_code=status,headers=dict(response.headers))
        return response

    def error(self, request, status):
        title='Страница не найдена' if status==404 else 'Библиотека временно недоступна' if status==503 else 'Некорректный адрес'
        return self.render(request,title=title+' | Logos',body=_header('<h1>'+title+'</h1><p>'+_link('/catalog','Вернуться к каталогу')+'</p>'),status=status)

    def redirect(self, path, request, *, preserve=False):
        if preserve:
            # Routing parameters only; no external destinations or arbitrary reflected query data.
            valid=[(key,value) for key,value in request.query_params.multi_items() if key in {'page','q','from','to','origin'} and len(value)<=160]
            if valid:
                path += '?' + urlencode(valid)
        return RedirectResponse(path,status_code=301,headers={'Cache-Control':'no-cache','X-Content-Type-Options':'nosniff'})

    def home(self, request):
        settings_status, settings_result = _call(api.get_public_settings)
        settings=settings_result['settings'] if settings_status==200 else {}
        status,payload=_call(api.get_public_bootstrap,limit=settings.get('home_latest_limit',6))
        if status != 200:
            return self.error(request,503)
        path='/'
        title=settings.get('seo_title',TITLE); description=settings.get('seo_description',DESCRIPTION)
        featured=settings.get('featured_materials') or []
        cards=[{**row,'category':{'slug':row['category_slug']}} for row in featured] if featured else payload['latest_publications']
        section='Рекомендуемые материалы' if featured else 'Новые материалы'
        projects=payload.get('collections') or []
        entrances='<form action="/materials" method="get"><label>Поиск по архиву <input name="q" maxlength="160"></label><button>Найти</button></form><p>'+_link('/materials?origin=author','Авторские работы')+' · '+_link('/materials?origin=archive','Архивные материалы')+' · '+_link('/dictionary','Словарь')+' · '+_link('/sources','Источники')+'</p>'
        if projects:
            entrances+='<h2>Спецпроекты и пособия</h2><ul>'+''.join('<li>'+_link('/projects/'+segment(row['slug']),row['title'])+'</li>' for row in projects)+'</ul>'
        return self.render(request,title=title,description=description,path=path,body=_header('<h1>'+escape(title)+'</h1><p>'+escape(settings.get('home_description',description))+'</p>'+entrances+'<h2>Рубрики</h2>'+_categories(payload['categories'])+'<h2>'+section+'</h2>'+_cards(cards)+'<section id="principles"><h2>Писание и жизнь Церкви</h2><p>В библиотеке собраны материалы для чтения Священного Писания и знакомства с православным вероучением. В статьях можно найти ссылки на святоотеческие толкования и другие церковные источники.</p></section>'),structured={'@type':'WebSite','name':settings.get('site_name','Logos'),'description':description},navigation_settings=settings)

    def project(self,request,slug):
        status,payload=_call(api.get_public_collection,slug)
        if status!=200:
            return self.error(request,404 if status==404 else 503)
        item=payload['item'];path='/projects/'+segment(item['slug'])
        if request.url.path.endswith('/'):
            return self.redirect(path,request)
        description=_plain(item['description'] or item['title'])
        body='<h1>'+escape(item['title'])+'</h1><p>'+escape(description)+'</p>'
        for section in item['sections']:
            body+='<h2>'+escape(section['title'])+'</h2><ol>'+''.join('<li>'+_link(article_path({'slug':row['slug'],'category':{'slug':row['category_slug']}}),row['title'])+'</li>' for row in section['items'])+'</ol>'
        if not item['sections']:
            body+='<p>Опубликованных материалов пока нет.</p>'
        elif item['kind']=='course':
            body+='<p>'+_link('/api/public/v1/sites/logos/collections/'+segment(item['slug'])+'/pdf','Скачать пособие (PDF)')+'</p>'
        return self.render(request,title=item['title']+' | Logos',description=description,path=path,body=_header(body),structured={'@type':'CollectionPage','name':item['title'],'description':description})

    def reference(self,request,identifier,kind):
        try:
            page=int(api._publication_parameter(request.query_params,'page','1',12))
            if page<1 or (page-1)*PAGE_SIZE>10_000:raise ValueError
        except ValueError:return self.error(request,400)
        status,payload=_call(api.get_public_work if kind=='works' else api.get_public_source,identifier,limit=PAGE_SIZE,offset=(page-1)*PAGE_SIZE)
        if status!=200:return self.error(request,404 if status in (400,404) else 503)
        row=payload['item'];title=row['title'] if kind=='works' else row.get('work_title') or row['description']
        if page>1 and not payload['items']:return self.error(request,404)
        body='<h1>'+escape(title)+'</h1>'
        if kind=='works':body+='<p>Связанные разборы могут содержать спойлеры.</p>'
        fields=('year','genre','creators','characters','questions') if kind=='works' else ('description','edition','archive_reference')
        for key in fields:
            if row.get(key):body+='<p>'+escape(str(row[key]))+'</p>'
        if row.get('work_author'):body+='<p>'+escape(row['work_author']['name'])+'</p>'
        if kind=='sources' and row.get('url'):
            from components.editorial_metadata import safe_url
            try:url=safe_url(row['url'])
            except ValueError:url=''
            if url:body+='<p>'+_link(url,'Документ')+'</p>'
        body+='<h2>Связанные публикации</h2>'+_cards(payload['items'])
        path='/'+kind+'/'+segment(identifier)
        if page>1:body+=_link(path+'?page='+str(page-1),'← Предыдущая')
        if page*PAGE_SIZE<payload['pagination']['total']:body+=_link(path+'?page='+str(page+1),'Следующая →')
        return self.render(request,title=title+' | Logos',description=_plain(title),path=path+('?page='+str(page) if page>1 else ''),body=_header(body),structured={'@type':'CollectionPage','name':title})

    def sources(self,request):
        try:
            page=int(api._publication_parameter(request.query_params,'page','1',12))
            if page<1 or (page-1)*PAGE_SIZE>10_000:raise ValueError
        except ValueError:return self.error(request,400)
        status,payload=_call(api.get_public_sources,limit=PAGE_SIZE,offset=(page-1)*PAGE_SIZE)
        if status!=200:return self.error(request,503)
        if page>1 and not payload['items']:return self.error(request,404)
        body='<h1>Источники</h1><ul>'+''.join('<li>'+_link('/sources/'+segment(row['id']),row.get('work_title') or row['description'])+'</li>' for row in payload['items'])+'</ul>'
        if page>1:body+=_link('/sources?page='+str(page-1),'← Предыдущая')
        if page*PAGE_SIZE<payload['pagination']['total']:body+=_link('/sources?page='+str(page+1),'Следующая →')
        return self.render(request,title='Источники | Logos',path='/sources'+('?page='+str(page) if page>1 else ''),body=_header(body),structured={'@type':'CollectionPage','name':'Источники'})

    def catalog(self, request):
        status,payload=_call(api.get_public_categories)
        if status!=200:
            return self.error(request,503)
        description='Рубрики, статьи, исследования и источники библиотеки Logos.'
        return self.render(request,title='База знаний | Logos',description=description,path='/catalog',body=_header('<h1>База знаний</h1>'+_categories(payload['items'])),structured={'@type':'CollectionPage','name':'База знаний','description':description})

    def collection(self, request, slug=None, *, legacy=False):
        item=None
        children=[]
        if slug is not None:
            status,payload=_call(api.get_public_category,slug)
            if status!=200:
                return self.error(request,404 if status==404 else 503)
            item=payload['item']
            children=payload.get('children', [])
        root=category_path(item['slug']) if item else '/materials'
        if legacy or (item and item['slug']!=slug) or request.url.path.endswith('/'):
            return self.redirect(root,request,preserve=True)
        try:
            params=request.query_params
            page_value=api._publication_parameter(params,'page','1',12)
            page=int(page_value)
            if page<1 or (page-1)*PAGE_SIZE>10_000:
                raise ValueError
            query=api._publication_parameter(params,'q','',160)
            start=api._publication_parameter(params,'from','',10)
            end=api._publication_parameter(params,'to','',10)
            origin=api._publication_parameter(params,'origin','',20)
        except ValueError:
            return self.error(request,400)
        values={'limit':PAGE_SIZE,'offset':(page-1)*PAGE_SIZE,'q':query,'from':start,'to':end,'origin':origin}
        if item:
            values['category']=item['slug']
        status,payload=_call(api.get_public_publications,**values)
        if status!=200:
            return self.error(request,400 if status==400 else 503)
        total=payload['pagination']['total']
        if page>1 and values['offset']>=total:
            return self.error(request,404)
        heading=item['title'] if item else 'Все материалы'
        description=_plain((item or {}).get('seo_description') or (item or {}).get('description') or f'Опубликованные материалы: {heading}')
        title=(item or {}).get('seo_title') or heading+' | Logos'
        noindex=bool(query or start or end or origin)
        canonical=root+('?' + urlencode({'page':page}) if page>1 and not noindex else '')
        # Visible editorial category text is not the bounded SEO summary.
        # Preserve its complete escaped paragraphs, including line breaks.
        visible_description=(item or {}).get('description')
        paragraph=('<p class="category-description">'+escape(visible_description)+'</p>'
                   if visible_description else '<p>'+escape(description)+'</p>')
        body='<h1>'+escape(heading)+'</h1>'+paragraph+_child_rubrics(children)
        active_filters=bool(query or start or end or origin)
        if total or active_filters:
            body += '<h2>'+('Материалы рубрики' if item else 'Все материалы')+'</h2>'
            body += _material_filters(root,query,start,end,origin)
        if total or active_filters or not children:
            body += '<p>Материалы не найдены.</p>' if active_filters and not payload['items'] else _cards(payload['items'])
        pages=[]
        def page_path(number):
            fields={key:value for key,value in {'q':query,'from':start,'to':end,'origin':origin,'page':number if number>1 else ''}.items() if value}
            return root+('?' + urlencode(fields) if fields else '')
        if page>1:
            pages.append(_link(page_path(page-1),'← Предыдущая'))
        if page*PAGE_SIZE<total and page*PAGE_SIZE<=10_000:
            pages.append(_link(page_path(page+1),'Следующая →'))
        if pages:
            body+='<nav aria-label="Страницы">'+' | '.join(pages)+'</nav>'
        return self.render(request,title=title,description=description,path=canonical,body=_header(body),structured={'@type':'CollectionPage','name':heading,'description':description},noindex=noindex)

    def publication(self, request, category, slug, *, legacy=False):
        status,payload=_call(api.get_public_publication,slug)
        if status!=200:
            return self.error(request,404 if status==404 else 503)
        article=payload['item']
        path=article_path(article)
        actual=(article.get('category') or {}).get('slug') or 'materials'
        if legacy or actual!=category or request.url.path.endswith('/'):
            return self.redirect(path,request)
        profile=_profile(article)
        description=_plain(profile.get('abstract') or article.get('excerpt') or f"Материал «{article['title']}» на Logos.")
        structured={'@type':'Article','headline':article['title'],'description':description,'datePublished':article['published_at'],'isPartOf':{'@type':'WebSite','name':'Logos','url':self.origin+'/'}}
        if _edition(article):
            structured['dateModified']=_edition(article)
        if profile.get('authors'):
            structured['author']=[{'@type':'Person','name':a['name'],'url':self.origin+author_path(a['id'])} for a in profile['authors']]
        if profile.get('keywords'):
            structured['keywords']=', '.join(profile['keywords'])
        cover=_cover(article,self.origin)
        if cover:
            structured['image']=cover
        return self.render(request,title=article['title']+' | Logos',description=description,path=path,kind='article',body=_article(article,self.origin),structured=structured,cover=cover,cover_alt=(article.get('cover_image') or {}).get('alt') if cover else None)

    def author(self, request, uid):
        status,payload=_call(api.get_public_author,uid)
        if status!=200:
            return self.error(request,404 if status in {400,404} else 503)
        author=payload['author']
        path=author_path(author['id'])
        if request.url.path.endswith('/'):
            return self.redirect(path,request)
        description=_plain(author.get('biography') or author['name'])
        return self.render(request,title=author['name']+' | Logos',description=description,path=path,body=_header('<h1>'+escape(author['name'])+'</h1><p>'+escape(author.get('biography',''))+'</p><h2>Опубликованные материалы</h2>'+_cards(payload['items'])),structured={'@type':'ProfilePage','mainEntity':{'@type':'Person','name':author['name']}})

    def info(self,request,slug):
        status,payload=_call(api.get_public_info_page,slug)
        if status!=200:
            return self.error(request,404 if status==404 else 503)
        item=payload['item']; path='/info/'+segment(item['slug'])
        if request.url.path.endswith('/'):
            return self.redirect(path,request)
        description=item.get('seo_description') or ''
        body='<h1>'+escape(item['title'])+'</h1>'+''.join('<p style="white-space:pre-wrap">'+escape(text)+'</p>' for text in item['paragraphs'])
        return self.render(request,title=item.get('seo_title') or item['title']+' | Logos',description=description,path=path,body=_header(body),structured={'@type':'WebPage','name':item['title']})

    def dictionary(self,request):
        if request.url.path.endswith('/'):
            return self.redirect('/dictionary',request,preserve=True)
        try:
            page=int(api._publication_parameter(request.query_params,'page','1',12))
            query=api._publication_parameter(request.query_params,'q','',100)
            if page<1 or (page-1)*PAGE_SIZE>10000:
                raise ValueError
        except ValueError:
            return self.error(request,400)
        status,payload=_call(api.get_public_dictionary,limit=PAGE_SIZE,offset=(page-1)*PAGE_SIZE,q=query)
        if status!=200:
            return self.error(request,400 if status==400 else 503)
        if page>1 and not payload['items']:
            return self.error(request,404)
        body='<h1>Словарь</h1><dl>'
        for row in payload['items']:
            item=row['article']
            body+='<dt>'+escape(row['term'])+'</dt><dd>'+escape(row['definition'])+' '+_link(article_path({'slug':item['slug'],'category':{'slug':item['category_slug']}}),item['title'])+'</dd>'
        body+='</dl>'
        if page>1:
            body+=_link('/dictionary?'+urlencode({'page':page-1,'q':query}),'← Предыдущая')
        if page*PAGE_SIZE<payload['pagination']['total']:
            body+=_link('/dictionary?'+urlencode({'page':page+1,'q':query}),'Следующая →')
        return self.render(request,title='Словарь | Logos',path='/dictionary'+('?'+urlencode({'page':page}) if page>1 and not query else ''),body=_header(body),noindex=bool(query),structured={'@type':'CollectionPage','name':'Словарь'})

    def sitemap(self, request):
        try:
            with api._public_db() as db:
                categories=api._load_categories(db)
                if categories is None:
                    return self.error(request,503)
                pub=api.PUBLICATION.c
                author_ids=func.jsonb_path_query_array(pub.editorial_metadata,literal_column("'$.authors[*].id'::jsonpath"),type_=JSONB)
                source_ids=func.jsonb_path_query_array(pub.editorial_metadata,literal_column("'$.bibliography[*].id'::jsonpath"),type_=JSONB)
                work_ids=func.jsonb_path_query_array(pub.editorial_metadata,literal_column("'$.reading_context.works[*].id'::jsonpath"),type_=JSONB)
                rows=db.execute(select(pub.slug,pub.category_id,pub.published_at,pub.edition_published_at,author_ids.label('author_ids'),source_ids.label('source_ids'),work_ids.label('work_ids')).where(*api._published_filter()).order_by(pub.id).limit(SITEMAP_LIMIT+1))
                paths={'/':None,'/catalog':None,'/materials':None,'/dictionary':None,'/sources':None}
                from components.site_settings import list_info_pages
                paths.update({'/info/'+segment(row['slug']):None for row in list_info_pages(db,public=True)})
                paths.update({'/projects/'+segment(row['slug']):None for row in api.public_collections(db)})
                cats={item['id']:item['slug'] for item in categories}
                paths.update({category_path(slug):None for slug in cats.values()})
                for row in rows:
                    category={'slug':cats[str(row.category_id)]} if str(row.category_id) in cats else None
                    path=article_path({'category':category,'slug':row.slug})
                    paths[path]=(row.edition_published_at or row.published_at).isoformat()
                    for uid in row.author_ids or []:
                        paths[author_path(uid)]=None
                    for uid in row.source_ids or []:paths['/sources/'+segment(uid)]=None
                    for uid in row.work_ids or []:paths['/works/'+segment(uid)]=None
                    if len(paths)>SITEMAP_LIMIT:
                        return self.error(request,503)
                root=ET.Element('urlset',xmlns=SITEMAP_NS)
                for path,stamp in sorted(paths.items()):
                    node=ET.SubElement(root,'url'); ET.SubElement(node,'loc').text=self.origin+path
                    if stamp:
                        ET.SubElement(node,'lastmod').text=stamp
                content=ET.tostring(root,encoding='utf-8',xml_declaration=True)
                if len(content)>50*1024*1024:
                    return self.error(request,503)
        except (SQLAlchemyError, ValueError):
            return self.error(request,503)
        response=Response(content,media_type='application/xml',headers={'Cache-Control':'no-cache','X-Content-Type-Options':'nosniff'})
        return response if request.method=='GET' else Response(status_code=200,headers=dict(response.headers))

    def robots(self,request):
        # Robots guidance, not access control. Only the existing public
        # image snapshots are discoverable; their UUID/visibility gates stay
        # in the media handlers. Google/Yandex support '*' and '$', not UUID
        # regexes, so use a UUID-like shape. Wildcards may match suffixes;
        # the actual router and media handler remain authoritative.
        uid = '*-*-*-*-*'
        public = '/api/public/v1/sites/logos'
        rules = (
            'User-agent: *',
            'Disallow: /editor',
            'Disallow: /api/',
            f'Allow: {public}/publications/{uid}/images/{uid}$',
            f'Allow: {public}/categories/{uid}/cover/{uid}$',
            f'Allow: {public}/logo/{uid}$',
            'Sitemap: '+self.origin+'/sitemap.xml',
        )
        response=Response('\n'.join(rules)+'\n',media_type='text/plain',headers={'Cache-Control':'no-cache'})
        return response if request.method=='GET' else Response(status_code=200,headers=dict(response.headers))


def install_public_pages(app, dist, editor_enabled=False, editor_path=DEFAULT_EDITOR_ENTRY, dynamic_entry=False):
    host=PublicPageHost(dist,editor_enabled,editor_path)
    for name in ('js','css','img','fonts','assets'):
        folder=host.dist/name
        if folder.is_dir():
            app.mount('/'+name,StaticFiles(directory=folder),name='logos-'+name)
    if (host.dist/'favicon.ico').is_file():
        app.add_api_route('/favicon.ico',lambda:FileResponse(host.dist/'favicon.ico',media_type='image/x-icon'),methods=['GET','HEAD'],include_in_schema=False)
    def home(request:Request): return host.home(request)
    def catalog(request:Request): return host.catalog(request) if not request.url.path.endswith('/') else host.redirect('/catalog',request)
    def materials(request:Request): return host.collection(request)
    def category(request:Request, slug:str): return host.collection(request,slug)
    def publication(request:Request, category:str,slug:str): return host.publication(request,category,slug)
    def author(request:Request,uid:str): return host.author(request,uid)
    def old_catalog(request:Request): return host.redirect('/catalog',request,preserve=True)
    def old_category(request:Request,slug:str): return host.collection(request,slug,legacy=True)
    def old_publication(request:Request,category:str,slug:str): return host.publication(request,category,slug,legacy=True)
    def editor(request:Request):
        return host.render(request,title='Редакция | Logos',body='',noindex=True,editor_entry=True) if host.editor_enabled else host.error(request,404)
    def editor_draft(request:Request,uid:str): return editor(request)
    def info(request:Request,slug:str): return host.info(request,slug)
    def dictionary(request:Request): return host.dictionary(request)
    def project(request:Request,slug:str): return host.project(request,slug)
    def work(request:Request,identifier:str): return host.reference(request,identifier,'works')
    def source(request:Request,identifier:str): return host.reference(request,identifier,'sources')
    def sources(request:Request): return host.sources(request)
    def sitemap(request:Request): return host.sitemap(request)
    def robots(request:Request): return host.robots(request)
    paths={'/':home,'/catalog':catalog,'/materials':materials,'/catalog/{slug}':category,'/catalog/{category}/{slug}':publication,'/authors/{uid}':author,
        '/lecture':old_catalog,'/lecture/{slug}':old_category,'/lecture/{category}/{slug}':old_publication,
        '/projects/{slug}':project,'/works/{identifier}':work,'/sources/{identifier}':source,'/sources':sources,'/info/{slug}':info,'/dictionary':dictionary,'/sitemap.xml':sitemap,'/robots.txt':robots}
    if editor_enabled and not dynamic_entry:
        paths.update({host.editor_path:editor, host.editor_path+'/categories':editor, host.editor_path+'/drafts/{uid}':editor_draft,
                      host.editor_path+'/settings':editor, host.editor_path+'/collections':editor})
    for path,endpoint in paths.items():
        app.add_api_route(path,endpoint,methods=['GET','HEAD'],include_in_schema=False)
        if path not in ('/','/sitemap.xml','/robots.txt'):
            app.add_api_route(path+'/',endpoint,methods=['GET','HEAD'],include_in_schema=False)
    def unknown(request:Request,path:str):
        if editor_enabled and dynamic_entry:
            # Never render an editor bundle or expose the configured prefix on a
            # nonmatching candidate. DB failure fails closed, not to the env path.
            headers={'X-Robots-Tag':'noindex, nofollow','Cache-Control':'no-store','X-Content-Type-Options':'nosniff'}
            candidate=entry_candidate(request.url.path,static_url=config.STATICS_URLPATH)
            if candidate is None:
                return Response(status_code=404,headers=headers)
            try:
                with Database.connect_database(editor=True) as db:
                    active=current_entry(db,static_url=config.STATICS_URLPATH)['path']
            except (SQLAlchemyError,EntryUnavailable):
                return Response(status_code=503,headers=headers)
            if candidate != active:
                return Response(status_code=404,headers=headers)
            return host.render(request,title='Редакция | Logos',body='',noindex=True,editor_entry=True,editor_entry_path=active)
        if path.startswith(('api/','static/')):
            return JSONResponse({'detail':'Not Found'},status_code=404,headers={'X-Robots-Tag':'noindex, nofollow','Cache-Control':'no-store'})
        return host.error(request,404)
    # Future explicit informational pages must be registered before this catch-all.
    app.add_api_route('/{path:path}',unknown,methods=['GET','HEAD'],include_in_schema=False)
