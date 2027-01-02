"""Version-bound works, scriptural references, patristic citations and appendices."""
from sqlalchemy import Integer, Uuid, column, select, table
from components.editorial_metadata import plain, parse_id, _ordered_snapshots

WORKS=table('editorial_works',column('id',Uuid),column('title'),column('kind'),column('year',Integer),column('genre'),column('creators'),column('characters'),column('questions'),column('version',Integer))
WORK_KINDS=('film','series','game','literature','animation','music','other')
# Book-specific chapter counts. Verse numbering varies by translation; syntactic
# ranges are bounded, and a supplied excerpt requires explicit source confirmation.
BOOKS={
'Бытие':50,'Исход':40,'Левит':27,'Числа':36,'Второзаконие':34,'Иисус Навин':24,'Судьи':21,'Руфь':4,
'1 Царств':31,'2 Царств':24,'3 Царств':22,'4 Царств':25,'1 Паралипоменон':29,'2 Паралипоменон':36,
'Ездра':10,'Неемия':13,'Есфирь':10,'Иов':42,'Псалтирь':151,'Притчи':31,'Екклесиаст':12,'Песнь песней':8,
'Исаия':66,'Иеремия':52,'Плач Иеремии':5,'Иезекииль':48,'Даниил':14,'Осия':14,'Иоиль':3,'Амос':9,'Авдий':1,'Иона':4,'Михей':7,'Наум':3,'Аввакум':3,'Софония':3,'Аггей':2,'Захария':14,'Малахия':4,
'Товит':14,'Иудифь':16,'Премудрость Соломона':19,'Премудрость Иисуса, сына Сирахова':51,'Варух':5,'Послание Иеремии':1,'1 Маккавейская':16,'2 Маккавейская':15,'3 Маккавейская':7,'2 Ездры':9,'3 Ездры':16,
'Матфей':28,'Марк':16,'Лука':24,'Иоанн':21,'Деяния':28,'Иаков':5,'1 Петра':5,'2 Петра':3,'1 Иоанна':5,'2 Иоанна':1,'3 Иоанна':1,'Иуда':1,'Римлянам':16,'1 Коринфянам':16,'2 Коринфянам':13,'Галатам':6,'Ефесянам':6,'Филиппийцам':4,'Колоссянам':4,'1 Фессалоникийцам':5,'2 Фессалоникийцам':3,'1 Тимофею':6,'2 Тимофею':4,'Титу':3,'Филимону':1,'Евреям':13,'Откровение':22}


def work_fields(payload):
    if payload['kind'] not in WORK_KINDS or (payload['year'] is not None and (type(payload['year']) is not int or not 1<=payload['year']<=2200)):
        raise ValueError('Некорректный вид или год произведения')
    return {'title':plain(payload['title'],255,required=True),'kind':payload['kind'],'year':payload['year'],
            **{key:plain(payload[key],limit) for key,limit in [('genre',200),('creators',1000),('characters',1000),('questions',2000)]}}


def exact_rows(values,limit,fields):
    if not isinstance(values,list) or len(values)>limit or any(not isinstance(row,dict) or set(row)!=fields for row in values):
        raise ValueError('Некорректные или слишком многочисленные связи')
    return values


def snapshot_context(db,payload,current,bibliography):
    if not isinstance(payload,dict) or set(payload)!={'work_ids','spoiler_warning','scripture','patristic','attachments'} or type(payload['spoiler_warning']) is not bool:
        raise ValueError('Некорректные сведения о публикации')
    sources={row['id']:row for row in bibliography}
    works=_ordered_snapshots(db,WORKS,payload['work_ids'],12,(current or {}).get('works',()))
    scripture=[];seen=set()
    for row in exact_rows(payload['scripture'],30,{'book','chapter','verse_start','verse_end','translation','source_id','excerpt','verified'}):
        book=row['book'];chapter=row['chapter'];start=row['verse_start'];end=row['verse_end']
        if not isinstance(book,str) or book not in BOOKS or type(chapter) is not int or not 1<=chapter<=BOOKS[book] or type(start) is not int or type(end) is not int or not 1<=start<=end<=176:
            raise ValueError('Некорректная библейская ссылка')
        version=plain(row['translation'],160);excerpt=plain(row['excerpt'],2000);source=row['source_id']
        if source is not None and str(parse_id(source)) not in sources:
            raise ValueError('Выберите источник из библиографии')
        if type(row['verified']) is not bool or (excerpt and (not version or not source or not row['verified'])) or (row['verified'] and not excerpt):
            raise ValueError('Текст требует перевода, источника и явной редакционной проверки')
        key=(book,chapter,start,end,version)
        if key in seen:raise ValueError('Библейская ссылка повторяется')
        seen.add(key)
        scripture.append({'book':book,'chapter':chapter,'verse_start':start,'verse_end':end,'reference':f'{book} {chapter}:{start}'+(f'–{end}' if end!=start else ''),'translation':version,'source_id':source,'excerpt':excerpt,'verified':row['verified']})
    patristic=[]
    for row in exact_rows(payload['patristic'],40,{'source_id','locator','mode'}):
        uid=str(parse_id(row['source_id']));source=sources.get(uid)
        if not source or row['mode'] not in ('quote','paraphrase') or not source.get('work_title') or not source.get('author_id'):
            raise ValueError('Выберите труд и автора из проверенного источника')
        patristic.append({'source_id':uid,'locator':plain(row['locator'],300,required=True),'mode':row['mode']})
    if len({(x['source_id'],x['locator'],x['mode']) for x in patristic})!=len(patristic):
        raise ValueError('Место цитирования повторяется')
    from components.editorial_media import _MEDIA, media_reference_guard, _ALLOWED, MAX_IMAGE_BYTES
    attachments=[];ids=set()
    for row in exact_rows(payload['attachments'],24,{'asset_id','description'}):
        asset_id=parse_id(row['asset_id'])
        if asset_id in ids:raise ValueError('Вложение повторяется')
        ids.add(asset_id);attachments.append({'asset_id':str(asset_id),'description':plain(row['description'],1000)})
    if ids:
        media_reference_guard(db);m=_MEDIA.c
        # Bytes never copied; admitted source assets are immutable. The exact
        # metadata and SHA are saved in the article's version.
        rows={row['id']:dict(row) for row in db.execute(select(m.id,m.original_name,m.mime_type,m.size_bytes,m.sha256).where(m.id.in_(ids),m.scope=="article_editor",m.is_public.is_(False),m.private_image.is_not(None),m.mime_type.in_(tuple(_ALLOWED)),m.size_bytes.between(1,MAX_IMAGE_BYTES))).mappings().all()}
        if set(rows)!=ids:raise ValueError('Приложение отсутствует в проверенной медиатеке')
        previous={r['asset_id']:r for r in (current or {}).get('attachments',[])}
        for attachment in attachments:
            saved=previous.get(attachment['asset_id']);row=rows[parse_id(attachment['asset_id'])]
            if saved and saved['sha256']!=row['sha256']:raise ValueError('Байты приложения изменились')
            attachment.update(name=row['original_name'],mime_type=row['mime_type'],size_bytes=row['size_bytes'],sha256=row['sha256'])
    return {'works':works,'spoiler_warning':payload['spoiler_warning'],'scripture':scripture,'patristic':patristic,'attachments':attachments}


def public_context(value):
    if not value:return None
    return {**value,'attachments':[{key:row[key] for key in ('asset_id','name','mime_type','size_bytes','description')} for row in value.get('attachments',[])]}
