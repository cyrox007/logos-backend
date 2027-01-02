"""Real HTTPS PDF download with a genuine published immutable image and Cyrillic text."""
from io import BytesIO
import os
import ssl
import subprocess
from unittest import TestCase, skipUnless
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from uuid import UUID, uuid4

from PIL import Image
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from components.auth.editor_sessions import issue_after_verified_login
from components.editorial_drafts import create_draft, save_draft, publish_draft, publication_lifecycle
from components.editorial_media import prepare_editor_image, store_editor_image
from tools.parallel_lane_fixture import full_scale_parallel, full_scale_labels

_DSN=os.getenv('LOGOS_EDITOR_TEST_DSN')
_ORIGIN=os.getenv('LOGOS_EDITOR_TEST_HTTPS')


def extract(data):
    return subprocess.run(['pdftotext','-layout','-','-'],input=data,capture_output=True,check=True,timeout=10).stdout.decode('utf-8')


@skipUnless(_DSN and _ORIGIN,'Requires local PostgreSQL and HTTPS')
class PdfHTTPContract(TestCase):
    def test_public_snapshot_pdf_cyrillic_notes_images_and_version(self):
        target=make_url(_DSN)
        self.assertEqual(target.host,'127.0.0.1');self.assertTrue(target.database.endswith('_test'))
        self.assertEqual(urlsplit(_ORIGIN).hostname,target.host);self.assertEqual(urlsplit(_ORIGIN).scheme,'https')
        tls=ssl.create_default_context(cafile=os.environ['LOGOS_EDITOR_TEST_CERT'])
        engine=create_engine(target);self.addCleanup(engine.dispose)
        uid=uuid4();slug='pdf-'+uuid4().hex;future=uuid4();alt=uuid4();note=uuid4().hex
        asset_ids=[];pub_ids=[]
        def cleanup():
            with engine.begin() as conn:
                for publication in pub_ids:conn.execute(text('DELETE FROM publications WHERE id=:id'),{'id':publication})
                for asset in asset_ids:conn.execute(text('DELETE FROM media_assets WHERE id=:id'),{'id':asset})
                conn.execute(text('DELETE FROM users WHERE uid=:id'),{'id':uid})
        self.addCleanup(cleanup)
        author={'id':str(uuid4()),'name':'Автор Иванов','biography':'Подтверждённая биография'}
        meta={'authors':[author],'abstract':'Аннотация издания','keywords':['история'],'bibliography':[{'id':str(uuid4()),'description':'Архивный источник','url':'https://example.test/never-fetch','archive_reference':'Ф. 1, д. 2, л. 3'}]}
        with Session(engine) as db,db.begin():
            db.execute(text("""INSERT INTO users(uid,phone,email,password,firstname,surname,patronymic,monc,holy_orders,role,user_image,status,register_date,is_deleted)
                VALUES(:id,:unique,:email,'fixture-only','Тест','Редактор','Тест',false,false,999,'fixture','offline',now(),false)"""),{'id':uid,'unique':str(uid),'email':f'{uid}@example.test'})
            db.execute(text('INSERT INTO editor_grants(user_uid) VALUES(:id)'),{'id':uid});token=issue_after_verified_login(db,uid)
            b=BytesIO();Image.new('RGB',(140,85),'#c1d9a1').save(b,'PNG');image=prepare_editor_image(b.getvalue(),'image/png','Контроль.png')
            asset=UUID(store_editor_image(db,image)['id']);asset_ids.append(asset)
            cover_buffer=BytesIO();Image.new('RGB',(90,64),'#4444aa').save(cover_buffer,'WEBP')
            cover=UUID(store_editor_image(db,prepare_editor_image(cover_buffer.getvalue(),'image/webp','Обложка.webp'))['id']);asset_ids.append(cover)
            from components.editorial_media import update_metadata
            update_metadata(db,cover,{'expected_version':0,'alt_text':'Обложка WebP','rights_holder':'Тест','source_note':'Синтетика'})
            private=UUID(store_editor_image(db,image)['id']);asset_ids.append(private)
            draft=create_draft(db,slug=slug,title='Историческое изследованіе',owner_uid=uid);pub=draft.publication_id;pub_ids.append(pub)
            body=f'''<h2>Первый раздел</h2><p>Публичный текст: мѣсто, <strong>жирный</strong>, <em>курсив</em>.<sup><a href="#note-{note}">[*]</a></sup></p>
<figure><img data-logos-editor-image="{asset}" alt="Подтверждённая иллюстрация"><figcaption>Рис. 1. Контрольный снимок</figcaption></figure>
<table data-logos-block="table"><thead><tr><th>Название</th><th>Значение</th></tr></thead><tbody><tr><td>Таблица</td><td>Данные</td></tr></tbody></table>
<figure><figcaption>Параллельная схема</figcaption><p><strong>Общий узел</strong></p><ol data-logos-block="flow-lanes"><li><strong>Левая ветвь</strong><ol data-logos-block="flow-lane"><li><b>↓</b> Шаг альфа</li><li>Шаг бета</li></ol></li><li><strong>Правая ветвь</strong><ol data-logos-block="flow-lane"><li>Шаг гамма</li><li><b>↓</b> Шаг дельта</li></ol></li></ol></figure>
{full_scale_parallel()}
<p id="note-{note}">Историческая сноска.<br>https://example.test/reference</p>'''
            v1=save_draft(db,pub,expected_version=0,editor_uid=uid,title='Историческое изследованіе',content=body,metadata=meta,cover_asset_id=cover)
            # A different still-private publication referencing a private asset must never be exported.
            private_draft=create_draft(db,slug=slug+'-private',title='Закрытый материал',owner_uid=uid);pub_ids.append(private_draft.publication_id)
            save_draft(db,private_draft.publication_id,expected_version=0,editor_uid=uid,title='Закрытый материал',content=f'<p>PRIVATE_BODY</p><img data-logos-editor-image="{private}" alt="PRIVATE_IMAGE">')
            db.execute(text("INSERT INTO publications(id,slug,title,content,source_type,is_published,published_at) VALUES(:id,:slug,'Будущее','FUTURE_BODY','article',true,now()+interval '1 day')"),{'id':future,'slug':slug+'-future'});pub_ids.append(future)
        def call(path,status):
            try:result=urlopen(Request(_ORIGIN+path,headers={'Accept':'application/pdf'}),context=tls,timeout=20)
            except HTTPError as exc:result=exc
            with result:
                data=result.read();self.assertEqual(result.status,status,data[:200]);return data,result.headers
        base='/api/public/v1/sites/logos/publications/'+slug;pdf=base+'/pdf'
        call(pdf,404);call(base+'-private/pdf',404);call(base+'-future/pdf',404)
        with Session(engine) as db,db.begin():publish_draft(db,pub,expected_version=v1.version,editor_token=token,include_images=True,expected_state_version=0)
        data,headers=call(pdf+'?expected_version=1',200)
        self.assertTrue(data.startswith(b'%PDF-'));self.assertLess(len(data),16*1024*1024)
        self.assertEqual(headers['Content-Type'],'application/pdf');self.assertIn('-v1.pdf',headers['Content-Disposition']);self.assertIn('no-store',headers['Cache-Control']);self.assertEqual(headers['X-Robots-Tag'],'noindex, nofollow')
        document=extract(data)
        for value in ('Историческое изследованіе','Автор Иванов','Первый раздел','мѣсто','жирный','курсив','Подтверждённая иллюстрация','Контрольный снимок','Историческая сноска','[1]','Архивный источник','Ф. 1, д. 2, л. 3','Таблица','Данные','Версия 1.',_ORIGIN+'/catalog/materials/'+slug):self.assertIn(value,document)
        expected_lane=('Общий узел','Левая ветвь','↓ Шаг альфа','Шаг бета','Правая ветвь','Шаг гамма','↓ Шаг дельта')
        offsets=[document.index(value) for value in expected_lane]
        self.assertEqual(offsets,sorted(offsets));self.assertEqual(document.count('↓'),23)
        full_offsets=[document.index(value) for value in full_scale_labels()]
        self.assertEqual(full_offsets, sorted(full_offsets))
        self.assertNotRegex(document,r'\d+\. Узел [489]\.')
        self.assertNotIn('1. Шаг',document);self.assertNotIn('2. Шаг',document)
        self.assertNotIn('PRIVATE_BODY',document);self.assertNotIn('PRIVATE_IMAGE',document);self.assertNotIn('[*]',document)
        images=subprocess.run(['pdfimages','-list','-'],input=data,capture_output=True,check=True,timeout=10).stdout.decode()
        self.assertEqual(sum(bool(__import__('re').match(r'^\s*\d+\s+\d+\s+image\s',line)) for line in images.splitlines()),2,images)
        self.assertIn('Обложка WebP',document)
        self.assertIn('image',images)
        # Unpublished changes, including metadata, must not affect export.
        with Session(engine) as db,db.begin():
            v2=save_draft(db,pub,expected_version=1,editor_uid=uid,title='Новая редакция',content='<p>Только новая версия</p>',metadata=meta|{'abstract':'Новая аннотация'},cover_asset_id=None)
        old,_=call(pdf+'?expected_version=1',200)
        self.assertIn('Публичный текст',extract(old));self.assertNotIn('Только новая версия',extract(old))
        call(pdf+'?expected_version=2',409);call(pdf+'?expected_version=1&expected_version=1',422)
        with Session(engine) as db,db.begin():publish_draft(db,pub,expected_version=v2.version,editor_token=token,expected_state_version=1)
        call(pdf+'?expected_version=1',409)
        fresh,h=call(pdf+'?expected_version=2',200);rendered=extract(fresh)
        self.assertIn('Новая редакция',rendered);self.assertIn('Только новая версия',rendered);self.assertIn('Новая аннотация',rendered);self.assertNotIn('Публичный текст',rendered);self.assertNotIn('Подтверждённая иллюстрация',rendered);self.assertIn('-v2.pdf',h['Content-Disposition'])
        with Session(engine) as db,db.begin():publication_lifecycle(db,pub,operation='withdraw',expected_version=2,expected_state_version=2,editor_token=token)
        call(pdf,404);call(pdf+'?expected_version=2',404)
        # Unknown legacy edition is exportable but not assigned a fictitious version.
        with engine.begin() as conn:
            conn.execute(text("INSERT INTO publications(id,slug,title,content,source_type,is_published,published_at) VALUES(:id,:slug,'Старая статья','<p>Исторический текст</p>','article',true,now())"),{'id':alt,'slug':slug+'-legacy'});pub_ids.append(alt)
        legacy,h=call(base+'-legacy/pdf',200);self.assertIn('Старая статья',extract(legacy));self.assertNotIn('Опубликованная версия',extract(legacy));self.assertNotIn('-v0.pdf',h['Content-Disposition'])
        # Font preflight fails clearly; don't fall back to a broken Latin-only export.
        from components.publication_pdf import _fonts,PdfUnavailable,BoundedBytes,MAX_PDF_BYTES,PdfLimit
        with patch.dict(os.environ,{'LOGOS_PDF_FONT_DIR':'/nonexistent-logos-font-fixture'}):
            with self.assertRaises(PdfUnavailable):_fonts()
        stream=BoundedBytes();stream.seek(MAX_PDF_BYTES)
        with self.assertRaises(PdfLimit):stream.write(b'x')

    def test_worker_deadline_reaps_process_and_input_bound(self):
        from multiprocessing import active_children
        from time import monotonic
        from components.publication_pdf import _render_bounded, ReadingTree, PdfLimit, MAX_TEXT, _SLOT, get_public_pdf
        from starlette.requests import Request
        self.assertTrue(_SLOT.acquire(blocking=False))
        try: self.assertEqual(get_public_pdf(Request({"type":"http","method":"GET","headers":[],"query_string":b""}),"fixture").status_code,429)
        finally: _SLOT.release()
        before={child.pid for child in active_children()}
        with self.assertRaises(PdfLimit):
            _render_bounded({},'https://example.test/','<p>Тест</p>',{},None,monotonic()+0.02)
        self.assertEqual({child.pid for child in active_children()},before)
        with self.assertRaises(PdfLimit):ReadingTree('x'*(MAX_TEXT+1),monotonic()+1)
