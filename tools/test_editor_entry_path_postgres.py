"""Actual isolated HTTPS with a non-default editor entry and unchanged API access."""
import base64
import json
import os
import ssl
from html.parser import HTMLParser
from http.cookies import SimpleCookie
from unittest import TestCase
from urllib.error import HTTPError
from urllib.request import build_opener, HTTPSHandler, HTTPRedirectHandler, ProxyHandler, Request
from urllib.parse import urlsplit
from uuid import uuid4

import qrcode
from qrcode.image.svg import SvgPathFillImage
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from components.auth.editor_sessions import set_editor_password


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Meta(HTMLParser):
    def __init__(self, body):
        super().__init__(); self.values = {}; self.feed(body.decode())
    def handle_starttag(self, tag, attrs):
        row = dict(attrs)
        if tag == 'meta': self.values[row.get('name')] = row.get('content')


class ConfiguredEditorHTTP(TestCase):
    def test_entry_and_login_boundaries(self):
        dsn = make_url(os.environ['LOGOS_EDITOR_TEST_DSN'])
        origin = os.environ['LOGOS_EDITOR_TEST_HTTPS']
        path = os.environ['LOGOS_EDITOR_PATH']
        editor = os.environ['LOGOS_FRONTEND_EDITOR'] == '1'
        self.assertEqual(dsn.host, '127.0.0.1'); self.assertTrue(dsn.database.endswith('_test'))
        self.assertEqual(urlsplit(origin).hostname, dsn.host); self.assertEqual(urlsplit(origin).scheme, 'https')
        self.assertNotEqual(path, '/editor')
        opener = build_opener(ProxyHandler({}), NoRedirect(), HTTPSHandler(context=ssl.create_default_context(cafile=os.environ['LOGOS_EDITOR_TEST_CERT'])))

        def call(url, expected, method='GET', payload=None, headers=None):
            h = dict(headers or {}); data = None
            if payload is not None:
                data = json.dumps(payload).encode(); h['Content-Type'] = 'application/json'
            try: result = opener.open(Request(origin + url, method=method, headers=h, data=data), timeout=7)
            except HTTPError as exc: result = exc
            with result:
                self.assertEqual(result.status, expected, (method, url, result.status))
                self.assertIsNone(result.headers.get('Location'))
                return result.read(), result.headers

        for url in ('/', '/catalog', '/robots.txt', '/sitemap.xml'):
            body, _ = call(url, 200); self.assertNotIn(path.encode(), body)
        for url in ('/editor', '/editor/', '/editor/categories', '/editor/settings', '/editor/collections', '/editor/drafts/' + str(uuid4()), path + '/unknown'):
            body, h = call(url, 404)
            self.assertEqual(h['Cache-Control'], 'no-store'); self.assertEqual(h['X-Robots-Tag'], 'noindex, nofollow')
            self.assertNotIn(path.encode(), body)
            self.assertEqual(Meta(body).values.get('logos-editor-entry-path'), '' if editor else None)
        for suffix in ('', '/', '/settings', '/collections', '/categories', '/drafts/' + str(uuid4())):
            body, h = call(path + suffix, 200 if editor else 404)
            self.assertEqual(h['X-Robots-Tag'], 'noindex, nofollow'); self.assertEqual(h['Cache-Control'], 'no-store')
            self.assertEqual(Meta(body).values.get('logos-editor-entry-path'), path if editor else None)
            _, head = call(path + suffix, 200 if editor else 404, method='HEAD')
            self.assertEqual(head['X-Robots-Tag'], 'noindex, nofollow')
        if not editor:
            call('/api/editor/me', 404); return

        # Same API, origin and anonymous cookie gate; the entry path grants no rights.
        api = '/api/editor'; same = {'Origin': origin}
        call(api+'/me', 403); call(api+'/me', 401, headers=same)
        call(api+'/me', 403, headers={'Origin':'https://outside.invalid'})
        call(api+'/session/qr',403,'POST',{}, {'Origin':'https://outside.invalid'})
        engine = create_engine(dsn); self.addCleanup(engine.dispose)
        uid = uuid4(); login = 'fixture-'+uid.hex; password = 'stand-only-test-passphrase'
        with Session(engine) as db, db.begin():
            db.execute(text("""INSERT INTO users(uid,phone,email,password,firstname,surname,patronymic,monc,holy_orders,role,user_image,status,register_date,is_deleted)
                VALUES(:id,:phone,:email,'fixture-only','Тест','','',false,false,999,'fixture','offline',now(),false)"""),
                {'id':uid,'phone':str(uid),'email':str(uid)+'@example.test'})
            db.execute(text('INSERT INTO editor_grants(user_uid) VALUES(:uid)'), {'uid':uid})
            set_editor_password(db, uid, login, password)
        qr_id = None
        try:
            _, ph = call(api+'/session/password',204,'POST',{'login':login,'password':password},same)
            phone = SimpleCookie(ph['Set-Cookie'])['__Secure-logos-editor']; phone_header = {**same,'Cookie':phone.key+'='+phone.value}
            qr_body, qh = call(api+'/session/qr',201,'POST',{},same)
            qr = json.loads(qr_body); qr_id = qr['id']; browser = SimpleCookie(qh['Set-Cookie'])['__Secure-logos-qr']
            browser_header = {**same,'Cookie':browser.key+'='+browser.value}
            # Exact generated QR image represents the configured entry, not /editor.
            expected = qrcode.QRCode(box_size=8,border=4,image_factory=SvgPathFillImage)
            expected.add_data(origin+path+'#qr='+qr_id)
            self.assertEqual(qr['image'],'data:image/svg+xml;base64,'+base64.b64encode(expected.make_image().to_string()).decode())
            payload = {'id':qr_id}
            call(api+'/session/qr/finish',202,'POST',payload,browser_header)
            call(api+'/session/qr/approve',401,'POST',payload,same)
            call(api+'/session/qr/approve',403,'POST',payload,{**phone_header,'Origin':'https://outside.invalid'})
            call(api+'/session/qr/approve',204,'POST',payload,phone_header)
            _, finished = call(api+'/session/qr/finish',204,'POST',payload,browser_header)
            desktop = SimpleCookie('; '.join(finished.get_all('Set-Cookie')))['__Secure-logos-editor']
            body, _ = call(api+'/me',200,headers={**same,'Cookie':desktop.key+'='+desktop.value})
            self.assertEqual(json.loads(body)['uid'],str(uid))
            call(api+'/session/qr/finish',410,'POST',payload,browser_header)
        finally:
            with engine.begin() as conn:
                if qr_id: conn.execute(text('DELETE FROM editor_qr_logins WHERE request_id=CAST(:id AS uuid)'),{'id':qr_id})
                conn.execute(text('DELETE FROM users WHERE uid=:uid'),{'uid':uid})
