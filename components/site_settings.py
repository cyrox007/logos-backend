"""One authoritative settings record and existing page/block store."""
import re
from uuid import uuid4
from urllib.parse import quote
from sqlalchemy import table, column, select, update, insert, delete, func, Uuid, Integer, LargeBinary
from sqlalchemy.dialects.postgresql import JSONB
from components.editorial_metadata import plain, parse_id

SETTINGS = table('site_settings', column('id', Integer), column('version', Integer), column('values', JSONB))
LOGO = table('site_logo_snapshot',column('site_id',Integer),column('id',Uuid),column('source_asset_id',Uuid),
             column('mime_type'),column('image_bytes',LargeBinary),column('size_bytes',Integer),column('alt_text'))
PAGES = table('pages', column('id', Uuid), column('slug'), column('title'), column('seo_title'),
              column('seo_description'), column('is_published'), column('editorial_version', Integer), column('updated_at'))
BLOCKS = table('page_blocks', column('id', Uuid), column('page_id', Uuid), column('block_type'),
               column('position', Integer), column('settings', JSONB), column('is_enabled'), column('updated_at'))
DEFAULTS = {
    'site_name':'Логос', 'wordmark':'λόγος', 'tagline':'православная библиотека',
    'footer_description':'Православная библиотека о Писании и жизни Церкви.',
    'footer_title':'Православие и Логос', 'footer_credit':'Содержание и представление — Logos',
    'home_description':'Статьи о православной вере, святых отцах, богослужении и церковной истории.',
    'seo_title':'Православие и Логос — православная библиотека',
    'seo_description':'Священное Писание, святоотеческие толкования, богослужение и история Православной Церкви.',
    'contact_email':'', 'home_latest_limit':6, 'editorial_review_required':False,
    'menu':None, 'footer_menu':None, 'home_featured_ids':[], 'metrica_counter_id':None,
}
# Match the existing client fallback; keep the stored None/explicit menu unchanged.
DEFAULT_MENU = (
    ('Главная', '/'), ('Каталог знаний', '/catalog'), ('Словарь', '/dictionary'),
    ('Источники', '/sources'), ('О проекте', '/#principles'),
)
PUBLIC_KEYS = set(DEFAULTS)-{'editorial_review_required','home_featured_ids'}
_SLUG = re.compile(r'[a-z0-9]+(?:-[a-z0-9]+)*')
_METRICA_COUNTER = re.compile(r'[1-9][0-9]{0,9}')

def _metrica_counter(value):
    if value is None:
        return None
    if not isinstance(value, str) or not _METRICA_COUNTER.fullmatch(value):
        raise ValueError('Некорректный номер счётчика')
    return value

class SettingsConflict(ValueError):
    pass

def resolved_menu(configured):
    return [{'label': label, 'path': path} for label, path in DEFAULT_MENU] if configured is None else configured


def _with_root_rubrics(db, configured):
    from components.editorial_categories import public_category_rows
    categories = public_category_rows(db)
    if categories is None:
        raise SettingsConflict('Рубрики недоступны')
    rubrics = [{'label': row['title'], 'path': '/catalog/' + quote(row['slug'], safe='')}
               for row in categories if row['parent_id'] is None]
    # Category links are derived, never persisted. Drop stale/custom category paths
    # (including aliases) rather than linking a hidden or moved rubric twice.
    if configured is not None:
        configured = [row for row in configured if not row['path'].startswith('/catalog/')]
    if not rubrics:
        return configured
    return [*resolved_menu(configured), *rubrics]


def read_settings(db, *, public=False):
    row = db.execute(select(SETTINGS).where(SETTINGS.c.id == 1)).mappings().one()
    values = {**DEFAULTS, **row['values']}
    # A manually damaged/legacy value must never enable a third-party script.
    try:
        values['metrica_counter_id'] = _metrica_counter(values['metrica_counter_id'])
    except ValueError:
        values['metrica_counter_id'] = None
    logo=db.execute(select(LOGO.c.id,LOGO.c.alt_text,LOGO.c.source_asset_id).where(LOGO.c.site_id==1)).one_or_none()
    if public:
        visible = {row['slug'] for row in list_info_pages(db, public=True)}
        from components.editorial_collections import public_collections
        projects={row['slug'] for row in public_collections(db)} if any(row['path'].startswith('/projects/') for key in ('menu','footer_menu') for row in values[key] or []) else set()
        for key in ('menu','footer_menu'):
            if values[key] is not None:
                values[key] = [row for row in values[key] if (not row['path'].startswith('/info/') or row['path'][6:] in visible) and (not row['path'].startswith('/projects/') or row['path'][10:] in projects)]
        values['menu'] = _with_root_rubrics(db, values['menu'])
        from components.editorial_relationships import public_targets
        result={key: values[key] for key in PUBLIC_KEYS}
        result['featured_materials']=public_targets(db,values['home_featured_ids'])
        if logo:
            result['logo_image']={'url':f'/api/public/v1/sites/logos/logo/{logo.id}','alt':logo.alt_text}
        return result
    return {'version':row['version'], 'values':values, 'logo':{'asset_id':str(logo.source_asset_id),'alt':logo.alt_text} if logo else None}

def get_setting(db, key):
    if key not in DEFAULTS:
        raise ValueError('Неизвестная настройка')
    return read_settings(db)['values'][key]

def _menu(value):
    if value is None:
        return None
    if not isinstance(value,list) or len(value)>12:
        raise ValueError('Некорректное меню')
    result=[]
    for row in value:
        if not isinstance(row,dict) or set(row)!={'label','path'}:
            raise ValueError('Некорректная ссылка меню')
        path=row['path']
        if not isinstance(path,str) or not (path in {'/','/catalog','/materials','/dictionary','/sources','/#principles'} or
                (path.startswith('/info/') and _SLUG.fullmatch(path[6:]) and len(path)<=126) or
                (path.startswith('/projects/') and _SLUG.fullmatch(path[10:]) and len(path)<=110)):
            raise ValueError('Допустимы только внутренние страницы')
        result.append({'label':plain(row['label'],70,required=True),'path':path})
    if len({r['path'] for r in result}) != len(result):
        raise ValueError('Повторяющаяся ссылка меню')
    return result

def write_settings(db, payload):
    if not isinstance(payload,dict) or set(payload)!={'expected_version','values'} or type(payload['expected_version']) is not int:
        raise ValueError('Некорректные настройки')
    values=payload['values']
    if not isinstance(values,dict) or set(values) not in (set(DEFAULTS), set(DEFAULTS)-{'metrica_counter_id'}):
        raise ValueError('Неизвестные настройки')
    limits={'site_name':80,'wordmark':32,'tagline':100,'footer_description':500,'footer_title':120,
            'footer_credit':120,'home_description':500,'seo_title':255,'seo_description':500,'contact_email':254}
    result={key:plain(values[key],limit,required=key in ('site_name','wordmark','seo_title')) for key,limit in limits.items()}
    if result['contact_email'] and not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+',result['contact_email']):
        raise ValueError('Некорректный адрес связи')
    if type(values['home_latest_limit']) is not int or not 1<=values['home_latest_limit']<=12 or type(values['editorial_review_required']) is not bool:
        raise ValueError('Некорректные настройки редакции')
    result.update({k:values[k] for k in ('home_latest_limit','editorial_review_required')})
    result.update({k:_menu(values[k]) for k in ('menu','footer_menu')})
    from components.editorial_relationships import _ids, public_targets
    featured=_ids(values['home_featured_ids'],12)
    current=read_settings(db)['values']
    # Previous clients omitted this optional key; preserve the saved counter in
    # their full settings update. The version CAS below still detects concurrent
    # enable/disable and all other settings changes.
    result['metrica_counter_id']=_metrica_counter(values.get('metrica_counter_id',current['metrica_counter_id']))
    existing=set(current['home_featured_ids'])
    new=set(featured)-existing
    if {r['id'] for r in public_targets(db,sorted(new))}!=new:
        raise ValueError('Выберите опубликованные материалы')
    result['home_featured_ids']=featured
    updated=db.execute(update(SETTINGS).where(SETTINGS.c.id==1,SETTINGS.c.version==payload['expected_version'])
        .values(version=SETTINGS.c.version+1, values=result).returning(SETTINGS.c.version)).scalar_one_or_none()
    if updated is None:
        raise SettingsConflict('Настройки изменились. Обновите страницу.')
    return read_settings(db)

def change_logo(db,payload):
    from components.editorial_media import media_reference_guard, read_editor_image
    if not isinstance(payload,dict) or set(payload)!={'expected_version','asset_id','confirm_public','alt'} or payload['confirm_public'] is not True or type(payload['expected_version']) is not int:
        raise ValueError('Подтвердите публикацию логотипа')
    alt=plain(payload['alt'],300)
    version=db.execute(select(SETTINGS.c.version).where(SETTINGS.c.id==1).with_for_update()).scalar_one()
    if version!=payload['expected_version']:
        raise SettingsConflict('Настройки изменились')
    media_reference_guard(db)
    image=None
    if payload['asset_id'] is not None:
        uid=parse_id(payload['asset_id'])
        image=read_editor_image(db,uid)
        if image is None:
            raise ValueError('Выберите изображение медиатеки')
    db.execute(delete(LOGO).where(LOGO.c.site_id==1))
    if image:
        data=bytes(image.private_image)
        db.execute(insert(LOGO).values(site_id=1,id=uuid4(),source_asset_id=uid,mime_type=image.mime_type,image_bytes=data,size_bytes=len(data),alt_text=alt))
    db.execute(update(SETTINGS).where(SETTINGS.c.id==1).values(version=version+1))
    return read_settings(db)

def read_info_page(db, slug, *, public=True):
    query=select(PAGES).where(PAGES.c.slug==slug)
    if public:
        query=query.where(PAGES.c.is_published.is_(True))
    row=db.execute(query).mappings().one_or_none()
    if row is None:
        return None
    blocks=db.execute(select(BLOCKS.c.settings).where(BLOCKS.c.page_id==row['id'],BLOCKS.c.block_type=='text',BLOCKS.c.is_enabled.is_(True))
        .order_by(BLOCKS.c.position,BLOCKS.c.id).limit(100)).scalars().all()
    item={'slug':row['slug'],'title':row['title'],'seo_title':row['seo_title'],'seo_description':row['seo_description'],
          'paragraphs':[block['text'] for block in blocks if isinstance(block,dict) and isinstance(block.get('text'),str)]}
    if not public:
        item.update({'version':row['editorial_version'],'is_published':row['is_published']})
    return item

def list_info_pages(db, *, public=False):
    query=select(PAGES.c.slug,PAGES.c.title,PAGES.c.is_published).order_by(PAGES.c.slug).limit(201)
    if public:
        query=query.where(PAGES.c.is_published.is_(True))
    rows=db.execute(query).mappings().all()
    if len(rows)>200:
        raise SettingsConflict('Достигнут предел списка страниц')
    return [dict(row) for row in rows]

def write_info_page(db, payload):
    fields={'slug','title','seo_title','seo_description','text','is_published','expected_version'}
    if not isinstance(payload,dict) or set(payload)!=fields:
        raise ValueError('Некорректная страница')
    slug=payload['slug']
    if not isinstance(slug,str) or len(slug)>120 or not _SLUG.fullmatch(slug):
        raise ValueError('Некорректный адрес')
    values={key:plain(payload[key],limit,required=key=='title') for key,limit in [('title',200),('seo_title',255),('seo_description',500)]}
    body=plain(payload['text'],20000)
    if type(payload['is_published']) is not bool or type(payload['expected_version']) is not int:
        raise ValueError('Некорректная версия страницы')
    values['is_published']=payload['is_published']
    if values['is_published'] and not body:
        raise ValueError('Укажите содержание перед публикацией')
    db.execute(select(func.pg_advisory_xact_lock(761005,3)))
    row=db.execute(select(PAGES).where(PAGES.c.slug==slug).with_for_update()).mappings().one_or_none()
    if row is None:
        if payload['expected_version']!=0 or db.scalar(select(func.count()).select_from(PAGES))>=200:
            raise SettingsConflict('Страница уже изменена или достигнут предел')
        uid=uuid4()
        db.execute(insert(PAGES).values(id=uid,slug=slug,editorial_version=1,**values))
        db.execute(insert(BLOCKS).values(id=uuid4(),page_id=uid,block_type='text',settings={'text':body},position=100,is_enabled=True))
    else:
        if row['editorial_version']!=payload['expected_version']:
            raise SettingsConflict('Страница изменилась. Обновите список.')
        uid=row['id']
        # Existing unknown/layout blocks are never discarded or silently flattened.
        blocks=db.execute(select(BLOCKS).where(BLOCKS.c.page_id==uid).with_for_update()).mappings().all()
        if len(blocks)>1 or (blocks and (blocks[0]['block_type']!='text' or set(blocks[0]['settings'])!={'text'})):
            raise SettingsConflict('Страница использует существующую составную разметку; ручное преобразование не выполняется')
        db.execute(update(PAGES).where(PAGES.c.id==uid).values(**values,editorial_version=row['editorial_version']+1,updated_at=func.now()))
        if blocks:
            db.execute(update(BLOCKS).where(BLOCKS.c.id==blocks[0]['id']).values(settings={'text':body},is_enabled=True,updated_at=func.now()))
        else:
            db.execute(insert(BLOCKS).values(id=uuid4(),page_id=uid,block_type='text',settings={'text':body},position=100,is_enabled=True))
    return read_info_page(db,slug,public=False)
