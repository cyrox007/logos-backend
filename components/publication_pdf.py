"""Bounded in-memory PDF of one current public publication snapshot.

No network fetching, editor/private assets, external HTML renderer or temporary files.
"""
from dataclasses import dataclass, field
from contextlib import nullcontext
from html import escape
from html.parser import HTMLParser
from io import BytesIO
import os
from pathlib import Path
import re
from threading import BoundedSemaphore
import multiprocessing
import logging
import sys
from time import monotonic

from fastapi import Request, Response
from fastapi.responses import JSONResponse
from PIL import Image, UnidentifiedImageError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from components.editorial_drafts import CATEGORY, DraftImageInvalid, _draft_image_ids, render_reading_html
from components.editorial_media import PUBLIC_IMAGE

MAX_HTML_BYTES = 512 * 1024
MAX_TEXT = 220_000
MAX_NODES = 5000
MAX_DEPTH = 32
MAX_IMAGE_BYTES = 12 * 1024 * 1024
MAX_IMAGE_PIXELS = 16_000_000
MAX_PDF_BYTES = 16 * 1024 * 1024
MAX_PAGES = 100
MAX_SECONDS = 12
_SLOT = BoundedSemaphore(1)
_LOG = logging.getLogger(__name__)
_NOTE = re.compile(r'^logos-section-note-[0-9a-f]{32}$')
_BLOCKS = {'p','h2','h3','h4','h5','h6','blockquote','ul','ol','li','table','figure','figcaption','img','div','hr','pre'}


class PdfLimit(ValueError):
    pass


class PdfUnavailable(RuntimeError):
    pass


class PdfConflict(ValueError):
    pass


class PdfNotFound(LookupError):
    pass


def _check(deadline):
    if monotonic() > deadline:
        raise PdfLimit('Превышено время подготовки PDF')


class BoundedBytes(BytesIO):
    def write(self, data):
        if self.tell()+len(data)>MAX_PDF_BYTES:
            raise PdfLimit('PDF превышает допустимый размер')
        return super().write(data)


@dataclass
class Node:
    tag: str
    attrs: dict = field(default_factory=dict)
    children: list = field(default_factory=list)


class ReadingTree(HTMLParser):
    def __init__(self, content, deadline):
        super().__init__(convert_charrefs=True)
        self.root=Node('root');self.stack=[self.root];self.nodes=0;self.chars=0;self.deadline=deadline
        self.feed(content);self.close()

    def _count(self):
        self.nodes+=1
        _check(self.deadline)
        if self.nodes>MAX_NODES or len(self.stack)>MAX_DEPTH:
            raise PdfLimit('Слишком сложная структура статьи для PDF')

    def handle_starttag(self,tag,attrs):
        self._count();node=Node(tag,dict(attrs));self.stack[-1].children.append(node)
        if tag not in {'br','img','hr'}:
            self.stack.append(node)

    def handle_endtag(self,tag):
        for i in range(len(self.stack)-1,0,-1):
            if self.stack[i].tag==tag:
                self.stack=self.stack[:i];break

    def handle_data(self,data):
        self._count();self.chars+=len(data)
        if self.chars>MAX_TEXT:
            raise PdfLimit('Статья слишком велика для PDF')
        self.stack[-1].children.append(data)


def _desc(node,tag):
    """Yield descendants in reading order (bounded by ReadingTree)."""
    if isinstance(node,Node):
        if node.tag==tag:
            yield node
        for child in node.children:
            yield from _desc(child,tag)


def _text(node):
    if isinstance(node,str):return node
    if node.tag=='br':return '\n'
    return ''.join(_text(child) for child in node.children)


def _fonts():
    try:
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont, TTFError
        directory=Path(os.environ.get('LOGOS_PDF_FONT_DIR','/usr/share/fonts/truetype/dejavu'))
        variants={'Logos':'DejaVuSans.ttf','Logos-Bold':'DejaVuSans-Bold.ttf','Logos-Oblique':'DejaVuSans-Oblique.ttf','Logos-BoldOblique':'DejaVuSans-BoldOblique.ttf'}
        for name,filename in variants.items():
            path=directory/filename
            if not path.is_file():
                raise PdfUnavailable('Для PDF нужны все четыре начертания DejaVu Sans')
            if name not in pdfmetrics.getRegisteredFontNames():
                try:
                    pdfmetrics.registerFont(TTFont(name,str(path)))
                except TTFError as exc:
                    raise PdfUnavailable('Некорректный кириллический шрифт PDF') from exc
        pdfmetrics.registerFontFamily('Logos',normal='Logos',bold='Logos-Bold',italic='Logos-Oblique',boldItalic='Logos-BoldOblique')
    except (ImportError,OSError) as exc:
        raise PdfUnavailable('Не установлены зависимости или кириллические шрифты PDF') from exc


def _citation(item, canonical):
    meta=item.get('editorial_metadata') or {}
    authors=', '.join(a['name'] for a in meta.get('authors',[]))
    version=item.get('published_version')
    return ' '.join(filter(None,[authors,item['title']+' // Православие и Логос.',
        'Опубликовано: '+item['published_at'].isoformat()[:10]+'.' if item.get('published_at') else '',
        'Редакция: '+item['edition_published_at'].isoformat()[:10]+'.' if item.get('edition_published_at') else '',
        f'Версия {version}.' if version is not None else '',canonical]))


def _load_snapshot(slug,expected_version,deadline,db=None):
    from handlers.main import handlers as api
    from handlers.main.public_pages import article_path,site_origin
    if not slug or len(slug)>255:
        raise PdfNotFound
    with (api._public_db() if db is None else nullcontext(db)) as db:
        row=db.execute(select(api.PUBLICATION).where(*api._published_filter(),api.PUBLICATION.c.slug==slug)).mappings().one_or_none()
        if row is None:
            raise PdfNotFound
        row=dict(row)
        _check(deadline)
        if expected_version is not None and row.get('published_version')!=expected_version:
            raise PdfConflict('Материал был обновлён. Откройте актуальную статью.')
        raw=row['content'] or ''
        if len(raw.encode('utf-8'))>MAX_HTML_BYTES:
            raise PdfLimit('Статья слишком велика для PDF')
        category=None
        if row['category_id'] is not None:
            category=db.execute(select(CATEGORY.c.slug).where(CATEGORY.c.id==row['category_id'],CATEGORY.c.is_visible.is_(True))).scalar_one_or_none()
        _check(deadline)
        canonical=site_origin()+article_path({'slug':row['slug'],'category':{'slug':category} if category else None})
        ids=_draft_image_ids(raw)
        cover_id=row.get('published_cover_asset_id')
        requested=ids|({cover_id} if cover_id is not None else set())
        im=PUBLIC_IMAGE.c; images={}; urls={}; cover=None
        if requested:
            columns=[im.id,im.source_asset_id,im.size_bytes,im.mime_type]
            if 'alt_text' in im:
                columns.append(im.alt_text)
            info=db.execute(select(*columns).where(im.publication_id==row['id'],im.source_asset_id.in_(requested))).mappings().all()
            _check(deadline)
            if len(info)!=len(requested) or sum(x['size_bytes'] for x in info)>MAX_IMAGE_BYTES or any(x['mime_type'] not in {'image/png','image/jpeg','image/webp'} or not 1<=x['size_bytes']<=4*1024*1024 for x in info):
                raise PdfLimit('Не удалось подготовить все опубликованные иллюстрации в пределах лимита PDF')
            blobs=dict(db.execute(select(im.id,im.image_bytes).where(im.publication_id==row['id'],im.id.in_([x['id'] for x in info]))).all())
            for x in info:
                _check(deadline);blob=bytes(blobs[x['id']])
                if len(blob)!=x['size_bytes']:
                    raise PdfUnavailable('Недоступна подтверждённая копия изображения')
                url=f"/api/public/v1/sites/logos/publications/{row['id']}/images/{x['id']}"
                images[url]=(blob,x['mime_type']);urls[x['source_asset_id']]=url
                if x['source_asset_id']==cover_id and cover_id not in ids:
                    cover=(url,x.get('alt_text') or '')
        sanitized=render_reading_html(raw,public_images=urls)
    _check(deadline)
    return row,canonical,sanitized,images,cover


class PdfRenderer:
    def __init__(self, deadline, images):
        from reportlab.lib import colors
        from reportlab.lib.enums import TA_CENTER
        from reportlab.lib.styles import ParagraphStyle
        from reportlab.lib.units import mm
        self.deadline=deadline;self.images=images;self.story=[];self.notes={};self.definitions={};self.image_cache={}
        self.metadata_chars=0
        self.available=168*mm; self.max_image_height=170*mm
        self.normal=ParagraphStyle('Body',fontName='Logos',fontSize=10.4,leading=15.0,spaceAfter=7,splitLongWords=True)
        self.title=ParagraphStyle('Title',parent=self.normal,fontName='Logos-Bold',fontSize=20,leading=26,spaceAfter=12,keepWithNext=True)
        self.heading=ParagraphStyle('Heading',parent=self.normal,fontName='Logos-Bold',fontSize=14,leading=19,spaceBefore=10,spaceAfter=6,keepWithNext=True)
        self.subheading=ParagraphStyle('Subheading',parent=self.heading,fontSize=12,leading=16)
        self.small=ParagraphStyle('Small',parent=self.normal,fontSize=9,leading=13,textColor=colors.HexColor('#35483e'))
        self.caption=ParagraphStyle('Caption',parent=self.small,alignment=TA_CENTER,spaceAfter=10)
        self.note=ParagraphStyle('Note',parent=self.small,leftIndent=8)
        self.cell=ParagraphStyle('Cell',parent=self.normal,fontSize=8.5,leading=12,spaceAfter=0)

    def paragraph(self,markup,style=None):
        from reportlab.platypus import Paragraph
        _check(self.deadline)
        if markup.strip():self.story.append(Paragraph(markup,style or self.normal))

    def inline(self,node):
        if isinstance(node,str):return escape(node)
        if node.tag=='br':return '<br/>'
        if node.tag in {'img','hr'}:return ''
        raw=''.join(self.inline(child) for child in node.children)
        if node.tag=='a':
            href=node.attrs.get('href','')
            if href.startswith('#') and href[1:] in self.notes and _text(node)=='[*]':
                return '['+str(self.notes[href[1:]])+']'
            return raw
        tag={'strong':'b','b':'b','em':'i','i':'i','u':'u','sup':'super','sub':'sub'}.get(node.tag)
        return f'<{tag}>{raw}</{tag}>' if tag else raw

    def image(self,url,alt=''):
        from reportlab.platypus import Image as FlowImage
        _check(self.deadline)
        if url not in self.images:
            raise PdfUnavailable('Недоступна опубликованная иллюстрация')
        if url not in self.image_cache:
            raw,mime=self.images[url]
            try:
                with Image.open(BytesIO(raw),formats={'image/png':['PNG'],'image/jpeg':['JPEG'],'image/webp':['WEBP']}[mime]) as image:
                    if image.width*image.height>MAX_IMAGE_PIXELS or image.width<=0 or image.height<=0 or getattr(image,'n_frames',1)!=1:
                        raise PdfLimit('Иллюстрация превышает допустимые размеры PDF')
                    image.thumbnail((1800,1800));image.load();alpha=image.convert('RGBA')
                    output=Image.new('RGB',alpha.size,'white');output.paste(alpha,mask=alpha.getchannel('A'))
                    target=BytesIO();output.save(target,'JPEG',quality=88,optimize=False);target.seek(0)
                    data=target.getvalue()
                    if len(data)+sum(len(value[0]) for value in self.image_cache.values())>MAX_PDF_BYTES:
                        raise PdfLimit('Иллюстрации превышают допустимый размер PDF')
                    self.image_cache[url]=(data,output.width,output.height)
            except (UnidentifiedImageError,OSError,Image.DecompressionBombError) as exc:
                raise PdfUnavailable('Не удалось прочитать опубликованную иллюстрацию') from exc
        data,width,height=self.image_cache[url]
        ratio=min(self.available/width,self.max_image_height/height,1)
        self.story.append(FlowImage(BytesIO(data),width=width*ratio,height=height*ratio,hAlign='CENTER'))
        if alt:self.paragraph(escape(alt),self.caption)

    def table(self,node):
        from reportlab.lib import colors
        from reportlab.platypus import LongTable, Paragraph, TableStyle
        rows=[];headers=0
        for row in _desc(node,'tr'):
            cells=[child for child in row.children if isinstance(child,Node) and child.tag in {'td','th'}]
            if not cells:continue
            if len(cells)>12 or any(len(_text(cell))>4000 or list(_desc(cell,'img')) for cell in cells):
                raise PdfLimit('Слишком сложная таблица для PDF')
            if not rows and all(c.tag=='th' for c in cells):headers=1
            rows.append([Paragraph(self.inline(cell) or '&nbsp;',self.cell) for cell in cells])
        if not rows:return
        cols=max(map(len,rows))
        if len(rows)*cols>600:raise PdfLimit('Слишком большая таблица для PDF')
        rows=[row+['']*(cols-len(row)) for row in rows]
        table=LongTable(rows,colWidths=[self.available/cols]*cols,repeatRows=headers,splitByRow=1,splitInRow=1)
        table.setStyle(TableStyle([('GRID',(0,0),(-1,-1),0.4,colors.HexColor('#ccd8ce')),('VALIGN',(0,0),(-1,-1),'TOP'),('LEFTPADDING',(0,0),(-1,-1),4),('RIGHTPADDING',(0,0),(-1,-1),4),('BACKGROUND',(0,0),(-1,headers-1),colors.HexColor('#f2f6f1'))] if headers else [('GRID',(0,0),(-1,-1),0.4,colors.HexColor('#ccd8ce')),('VALIGN',(0,0),(-1,-1),'TOP')]))
        self.story.append(table)

    def flow(self,node):
        _check(self.deadline)
        if isinstance(node,str):
            self.paragraph(escape(node));return
        tag=node.tag
        if tag=='p' and node.attrs.get('id') in self.notes:return
        if tag=='img':self.image(node.attrs.get('src'),node.attrs.get('alt',''));return
        if tag=='table':self.table(node);return
        if tag in {'ul','ol'}:
            index=0
            for child in node.children:
                if isinstance(child,Node) and child.tag=='li':
                    index+=1
                    prefix=f'{index}. ' if tag=='ol' else '• '
                    plain=[entry for entry in child.children if not isinstance(entry,Node) or entry.tag not in {'ul','ol','table','figure','img'}]
                    self.paragraph(escape(prefix)+''.join(self.inline(entry) for entry in plain))
                    for entry in child.children:
                        if isinstance(entry,Node) and entry.tag in {'ul','ol','table','figure','img'}:self.flow(entry)
                else:self.flow(child)
            edges=node.attrs.get('data-logos-edges')
            if edges:self.paragraph(escape('Связи: '+edges.replace(':',' → ').replace(',','; ')),self.small)
            return
        if tag in {'root','figure','div'}:
            for child in node.children:self.flow(child)
            return
        style=self.heading if tag=='h2' else self.subheading if tag in {'h3','h4','h5','h6'} else self.caption if tag=='figcaption' else self.normal
        # Normally figures are standalone; preserve all sanctioned copies even if nested in a paragraph.
        markup=self.inline(node)
        if tag=='pre':markup=markup.replace('\n','<br/>')
        self.paragraph(markup,style)
        for img in _desc(node,'img'):
            self.image(img.attrs.get('src'),img.attrs.get('alt',''))

    def content(self,html):
        tree=ReadingTree(html,self.deadline).root
        self.definitions={node.attrs['id']:node for node in _desc(tree,'p') if _NOTE.fullmatch(node.attrs.get('id',''))}
        def callouts(node):
            if not isinstance(node,Node) or node.attrs.get('id') in self.definitions:return
            if node.tag=='a':yield node
            for child in node.children:yield from callouts(child)
        for anchor in callouts(tree):
            href=anchor.attrs.get('href','')
            if href.startswith('#') and href[1:] in self.definitions and _text(anchor)=='[*]' and href[1:] not in self.notes:
                self.notes[href[1:]]=len(self.notes)+1
        self.flow(tree)
        if self.notes:
            self.paragraph('Сноски',self.heading)
            for identifier,number in self.notes.items():
                self.paragraph(f'[{number}] '+self.inline(self.definitions[identifier]),self.note)

    def metadata_line(self,value,style=None):
        # Bound the extra structured text across the whole document, including courses.
        self.metadata_chars+=len(value)
        if self.metadata_chars>MAX_TEXT:
            raise PdfLimit('Сведения об источниках превышают допустимый объём PDF')
        self.paragraph(escape(value),style)

    def reading_references(self,meta):
        # Sources and excerpts are from this exact published article snapshot,
        # never from current registry entries or an external scripture corpus.
        reading=meta.get('reading_context') or {}
        bibliography=meta.get('bibliography') or []
        sources={row['id']:(index,row) for index,row in enumerate(bibliography,1)}
        def source_label(identifier):
            if identifier not in sources:return ''
            index,row=sources[identifier]
            return ' — '.join(filter(None,[f'Источник [{index}]', (row.get('work_author') or {}).get('name'),row.get('work_title') or row['description']]))
        if reading.get('scripture'):
            self.paragraph('Библейские ссылки',self.heading)
            for row in reading['scripture']:
                self.metadata_line(' — '.join(filter(None,[row['reference'],row.get('translation'),source_label(row.get('source_id'))])))
                if row.get('verified') is True and row.get('excerpt') and row.get('translation') and row.get('source_id') in sources:
                    self.metadata_line('Проверенный текст: '+row['excerpt'],self.note)
        if reading.get('patristic'):
            self.paragraph('Святоотеческие ссылки',self.heading)
            for row in reading['patristic']:
                if row['source_id'] not in sources:continue
                self.metadata_line(' — '.join([source_label(row['source_id']),row['locator'],'Прямая цитата' if row['mode']=='quote' else 'Пересказ']))
        if bibliography:
            self.paragraph('Источники и литература',self.heading)
            for index,source in enumerate(bibliography,1):
                value=' — '.join(filter(None,[(source.get('work_author') or {}).get('name'),source.get('work_title'),source.get('edition'),source['description'],source.get('archive_reference'),source.get('url')]))
                self.metadata_line(f'{index}. '+value)

    def append_article(self,item,canonical,html,cover):
        # A course can contain the same footnote IDs in different articles.
        self.notes={};self.definitions={}
        meta=item.get('editorial_metadata') or {}
        authors=', '.join(a['name'] for a in meta.get('authors',[]))
        version=item.get('published_version')
        self.paragraph(escape(item['title']),self.title)
        if authors:self.paragraph(escape(authors),self.small)
        if version is not None:self.paragraph(f'Опубликованная версия {version}',self.small)
        if meta.get('abstract'):self.paragraph(escape(meta['abstract']))
        if cover:self.image(*cover)
        if (meta.get('reading_context') or {}).get('spoiler_warning'):
            self.paragraph('Внимание: материал содержит спойлеры.',self.heading)
        self.content(html)
        self.reading_references(meta)
        attachments=(meta.get('reading_context') or {}).get('attachments',[])
        if attachments:
            from urllib.parse import urlsplit,quote
            self.paragraph('Приложения',self.heading)
            origin=urlsplit(canonical);base=origin.scheme+'://'+origin.netloc+'/api/public/v1/sites/logos/publications/'+quote(item['slug'],safe='')+'/attachments/'
            for entry in attachments:
                path=base+quote(entry['asset_id'],safe='')
                self.paragraph('<link href="'+escape(path,quote=True)+'">'+escape(entry['name'])+'</link> — '+escape(entry['description'])+' ('+escape(entry['mime_type'])+', '+str(entry['size_bytes'])+' Б)')
        self.paragraph('Как цитировать материал',self.heading)
        self.paragraph(escape(_citation(item,canonical)),self.small)

    def finish(self,title,authors,canonical):
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.units import mm
        from reportlab.platypus import SimpleDocTemplate
        from reportlab.platypus.doctemplate import LayoutError
        target=BoundedBytes();doc=SimpleDocTemplate(target,pagesize=A4,leftMargin=18*mm,rightMargin=18*mm,topMargin=18*mm,bottomMargin=18*mm,title=title,author=authors,subject=canonical,pageCompression=1)
        def page(canvas,document):
            _check(self.deadline)
            if document.page>MAX_PAGES:raise PdfLimit('PDF превышает допустимое число страниц')
            canvas.setFont('Logos',8);canvas.drawRightString(A4[0]-18*mm,10*mm,str(document.page))
        try:doc.build(self.story,onFirstPage=page,onLaterPages=page)
        except LayoutError as exc:raise PdfLimit('Слишком сложная структура для печатного PDF') from exc
        _check(self.deadline)
        return target.getvalue()

    def build(self,item,canonical,html,cover):
        self.append_article(item,canonical,html,cover)
        authors=', '.join(a['name'] for a in (item.get('editorial_metadata') or {}).get('authors',[]))
        return self.finish(item['title'],authors,canonical)

    def build_course(self,item,canonical,chapters):
        from reportlab.platypus import PageBreak
        self.paragraph(escape(item['title']),self.title)
        self.paragraph('Учебное пособие',self.heading)
        if item['description']:self.paragraph(escape(item['description']))
        self.paragraph(escape(canonical),self.small)
        self.story.append(PageBreak());self.paragraph('Оглавление',self.title)
        for index,(section,chapter,url,html,cover) in enumerate(chapters,1):
            if index==1 or section!=chapters[index-2][0]:self.paragraph(escape(section),self.heading)
            self.paragraph(f'{index}. <link href="'+escape(url,quote=True)+'">'+escape(chapter['title'])+'</link>')
        for index,(section,chapter,url,html,cover) in enumerate(chapters,1):
            self.story.append(PageBreak());self.paragraph(f'Глава {index}. '+escape(section),self.small)
            self.append_article(chapter,url,html,cover)
        return self.finish(item['title'],'',canonical)


def _render_worker(connection,item,canonical,html,images,cover,seconds):
    # Defence in depth for the pure in-memory renderer: it has no reason to connect or resolve hosts.
    def no_network(event,args):
        if event in {'socket.connect','socket.getaddrinfo','socket.gethostbyname','socket.gethostbyaddr','socket.sendto'}:
            raise PdfUnavailable('Внешние ресурсы не загружаются при подготовке PDF')
    sys.addaudithook(no_network)
    try:
        _fonts()
        renderer=PdfRenderer(monotonic()+seconds,images)
        content=renderer.build_course(item,canonical,html) if isinstance(html,list) else renderer.build(item,canonical,html,cover)
        connection.send_bytes(b'PDF:'+content)
    except PdfLimit as exc:
        connection.send_bytes(b'LIMIT:'+str(exc).encode('utf-8'))
    except (PdfUnavailable,ImportError):
        connection.send_bytes(b'UNAVAILABLE')
    except Exception as exc:
        # Do not log article contents or attachment bytes.
        _LOG.error('PDF renderer failed: %s',type(exc).__name__)
        connection.send_bytes(b'UNAVAILABLE')
    finally:connection.close()


def _render_bounded(item,canonical,html,images,cover,deadline):
    remaining=deadline-monotonic()
    if remaining<=0:raise PdfLimit('Превышено время подготовки PDF')
    context=multiprocessing.get_context('spawn')
    receiver,sender=context.Pipe(duplex=False)
    child=context.Process(target=_render_worker,args=(sender,item,canonical,html,images,cover,remaining),daemon=True)
    started=False
    try:
        try:child.start();started=True
        except (OSError,RuntimeError) as exc:raise PdfUnavailable('Не удалось запустить подготовку PDF') from exc
        finally:sender.close()
        if not receiver.poll(max(0,deadline-monotonic())):
            raise PdfLimit('Превышено время подготовки PDF')
        try:result=receiver.recv_bytes(MAX_PDF_BYTES+16)
        except (EOFError,OSError) as exc:raise PdfUnavailable('Подготовка PDF завершилась без документа') from exc
        _check(deadline)
        if result.startswith(b'LIMIT:'):raise PdfLimit(result[6:].decode('utf-8'))
        if not result.startswith(b'PDF:') or not result[4:].startswith(b'%PDF-'):
            raise PdfUnavailable('Не удалось подготовить PDF')
        return result[4:]
    finally:
        receiver.close()
        if started:
            # Always reap our own worker, including timeout/client disconnect/failure.
            child.join(0.1)
            if child.is_alive():child.terminate();child.join(0.5)
            if child.is_alive():child.kill();child.join()
            child.close()


def _error(status,message,**headers):
    return JSONResponse({'detail':message},status_code=status,headers={'Cache-Control':'no-store','X-Robots-Tag':'noindex, nofollow','X-Content-Type-Options':'nosniff',**headers})


def get_public_pdf(request:Request,slug:str):
    query=request.query_params.multi_items()
    expected=None
    if query:
        if len(query)!=1 or query[0][0]!='expected_version' or not re.fullmatch(r'0|[1-9][0-9]{0,9}',query[0][1]):
            return _error(422,'Некорректная версия публикации')
        expected=int(query[0][1])
        if expected>2_147_483_647:return _error(422,'Некорректная версия публикации')
    if not _SLOT.acquire(blocking=False):return _error(429,'Подготовка PDF занята',**{'Retry-After':'3'})
    try:
        deadline=monotonic()+MAX_SECONDS
        item,canonical,html,images,cover=_load_snapshot(slug,expected,deadline)
        content=_render_bounded(item,canonical,html,images,cover,deadline)
    except PdfNotFound:return _error(404,'Материал не найден')
    except PdfConflict as exc:return _error(409,str(exc))
    except (PdfLimit,DraftImageInvalid) as exc:return _error(422,str(exc))
    except (PdfUnavailable,SQLAlchemyError,ImportError):return _error(503,'PDF временно недоступен')
    finally:_SLOT.release()
    name=re.sub(r'[^a-zA-Z0-9-]+','-',item['slug']).strip('-')[:100] or 'publication'
    version=item.get('published_version')
    if version is not None:name+=f'-v{version}'
    return Response(content,media_type='application/pdf',headers={'Content-Disposition':f'attachment; filename="{name}.pdf"','Cache-Control':'no-store, private','X-Robots-Tag':'noindex, nofollow','X-Content-Type-Options':'nosniff'})


def get_public_course_pdf(request:Request,slug:str):
    from handlers.main import handlers as api
    from handlers.main.public_pages import site_origin
    from components.editorial_collections import public_collection,course_manifest,PDF_VOLUME_SIZE
    from components.editorial_metadata import RegistryConflict
    from hashlib import md5
    from urllib.parse import quote
    pairs=request.query_params.multi_items();params=dict(pairs)
    volume=None;expected=None
    if pairs:
        if len(pairs)!=2 or set(params)!={'volume','expected_revision'} or not re.fullmatch(r'[1-9][0-9]?',params['volume']) or not re.fullmatch(r'[0-9a-f]{64}',params['expected_revision']):
            return _error(422,'Укажите номер тома и актуальную редакцию пособия')
        volume=int(params['volume']);expected=params['expected_revision']
    if not _SLOT.acquire(blocking=False):return _error(429,'Подготовка PDF занята',**{'Retry-After':'3'})
    try:
        deadline=monotonic()+MAX_SECONDS;chapters=[];images={};size=0
        with api._public_db() as db:
            item=public_collection(db,slug)
            if not item or item['kind']!='course':raise PdfNotFound
            revision,sequence=course_manifest(db,item)
            if volume is None:
                if len(sequence)>24:raise PdfLimit('Не более 24 глав в одной выгрузке. Выберите том пособия.')
                selected=sequence
            else:
                if revision!=expected:raise PdfConflict('Состав или редакция пособия изменились. Откройте актуальную страницу.')
                start=(volume-1)*PDF_VOLUME_SIZE
                if start>=len(sequence):raise PdfNotFound
                selected=sequence[start:start+PDF_VOLUME_SIZE]
            for section,target,(version,legacy_hash) in selected:
                chapter,url,html,blobs,cover=_load_snapshot(target['slug'],version,deadline,db=db)
                # Revalidate the exact projected public chapter even for legacy
                # rows without a publication version and concurrent withdrawals.
                if (str(chapter['id'])!=target['id'] or chapter['title']!=target['title']
                    or chapter.get('published_version')!=version
                    or (version is None and md5((chapter['content'] or '').encode(),usedforsecurity=False).hexdigest()!=legacy_hash)):
                    raise PdfConflict('Редакция главы изменилась. Откройте актуальную страницу.')
                size+=len(html.encode('utf-8'));images.update(blobs)
                if size>MAX_HTML_BYTES or sum(len(blob[0]) for blob in images.values())>MAX_IMAGE_BYTES:raise PdfLimit('Том превышает допустимый объём PDF. Скачайте отдельные статьи.')
                chapters.append((section['title'],chapter,url,html,cover));_check(deadline)
        if not chapters:raise PdfNotFound
        canonical=site_origin()+'/projects/'+quote(item['slug'],safe='')
        if volume is not None:item={**item,'title':item['title']+f' — том {volume}'}
        content=_render_bounded(item,canonical,chapters,images,None,deadline)
    except PdfNotFound:return _error(404,'Пособие, том или опубликованные главы не найдены')
    except PdfConflict as exc:return _error(409,str(exc))
    except (PdfLimit,DraftImageInvalid) as exc:return _error(422,str(exc))
    except (PdfUnavailable,SQLAlchemyError,ImportError,RegistryConflict):return _error(503,'PDF временно недоступен')
    finally:_SLOT.release()
    filename=item['slug']+(f'-volume-{volume}' if volume is not None else '')
    return Response(content,media_type='application/pdf',headers={'Content-Disposition':f'attachment; filename="{filename}.pdf"','Cache-Control':'no-store, private','X-Robots-Tag':'noindex, nofollow','X-Content-Type-Options':'nosniff'})
