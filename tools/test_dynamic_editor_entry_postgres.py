"""Real PostgreSQL + two Uvicorn processes + Nginx HTTPS routing regression."""
import base64
from concurrent.futures import ThreadPoolExecutor
from http.cookies import SimpleCookie
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import tempfile
import time
from unittest import TestCase
from urllib.error import HTTPError, URLError
from urllib.request import build_opener, HTTPSHandler, ProxyHandler, Request
from uuid import uuid4

import qrcode
from qrcode.image.svg import SvgPathFillImage
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from components.auth.editor_sessions import set_editor_password
from components.editor_entry_settings import initialize_entry, recover_entry
from tools.test_editor_entry_path_postgres import Meta, NoRedirect

ROOT=Path(__file__).resolve().parents[1]


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0))
        return sock.getsockname()[1]


class MainNavigation(HTMLParser):
    def __init__(self,body):
        super().__init__();self.in_nav=False;self.count=0;self.links=[];self.item=None;self.feed(body.decode())
    def handle_starttag(self,tag,attrs):
        attrs=dict(attrs)
        if tag=='nav' and attrs.get('aria-label')=='Основная навигация':self.in_nav=True;self.count+=1
        if self.in_nav and tag=='a':self.item={'path':attrs['href'],'label':''}
    def handle_data(self,data):
        if self.item is not None:self.item['label']+=data
    def handle_endtag(self,tag):
        if tag=='a' and self.item is not None:self.links.append(self.item);self.item=None
        if tag=='nav' and self.in_nav:self.in_nav=False


class DynamicEntryNginxPostgres(TestCase):
    def test_scoped_live_switch(self):
        dsn=make_url(os.environ['LOGOS_EDITOR_TEST_DSN'])
        self.assertEqual(dsn.host,'127.0.0.1'); self.assertTrue(dsn.database.endswith('_test'))
        engine=create_engine(dsn); self.addCleanup(engine.dispose)
        ports=set()
        while len(ports)<3: ports.add(free_port())
        public_port,editor_port,tls_port=ports
        origin=f'https://127.0.0.1:{tls_port}'
        old='/workspace-old-fixture'; paths=('/workspace-next-fixture','/workspace-race-fixture')
        admin,editor=uuid4(),uuid4(); password='stand-only-dynamic-passphrase'
        rubric,child,hidden=uuid4(),uuid4(),uuid4()
        slug='navigation-'+rubric.hex;child_slug='child-'+child.hex;hidden_slug='hidden-'+hidden.hex
        with Session(engine) as db,db.begin():
            self.assertEqual(db.scalar(text('SELECT version FROM editor_entry_settings WHERE id=1')),0)
            for uid,category_slug,parent,visible in ((rubric,slug,None,True),(child,child_slug,rubric,True),(hidden,hidden_slug,None,False)):
                db.execute(text("INSERT INTO categories(id,slug,title,parent_id,is_visible) VALUES(:id,:slug,'Рубрика Nginx стенда',:parent,:visible)"),{'id':uid,'slug':category_slug,'parent':parent,'visible':visible})
            for uid,role in ((admin,'admin'),(editor,'editor')):
                db.execute(text("""INSERT INTO users(uid,phone,email,password,firstname,surname,patronymic,monc,holy_orders,role,user_image,status,register_date,is_deleted)
                    VALUES(:id,:phone,:email,'fixture-only','Тест','','',false,false,999,'fixture','offline',now(),false)"""),{'id':uid,'phone':str(uid),'email':str(uid)+'@example.test'})
                db.execute(text('INSERT INTO editor_grants(user_uid,editor_role) VALUES(:uid,:role)'),{'uid':uid,'role':role})
                set_editor_password(db,uid,'fixture-'+uid.hex,password)
        processes=[]; qr_ids=[]
        def stop(proc):
            if proc.poll() is None:
                proc.terminate()
                try: proc.wait(timeout=10)
                except subprocess.TimeoutExpired: proc.kill();proc.wait()
        def cleanup():
            for proc in reversed(processes): stop(proc)
            with engine.begin() as conn:
                conn.execute(text('DELETE FROM editor_admin_audit WHERE actor_uid IN (:a,:e)'),{'a':admin,'e':editor})
                for qr_id in qr_ids:
                    conn.execute(text('DELETE FROM editor_qr_logins WHERE request_id=CAST(:id AS uuid)'),{'id':qr_id})
                conn.execute(text('DELETE FROM users WHERE uid IN (:a,:e)'),{'a':admin,'e':editor})
                for category_id in (child,rubric,hidden):conn.execute(text('DELETE FROM categories WHERE id=:id'),{'id':category_id})
                # Dedicated synthetic test database; restore the initial fixture only.
                conn.execute(text('UPDATE editor_entry_settings SET path=NULL,version=0 WHERE id=1'))
        self.addCleanup(cleanup)
        with tempfile.TemporaryDirectory(prefix='logos-dynamic-nginx-') as tmp:
            work=Path(tmp); cert=work/'cert.pem'; key=work/'key.pem'
            subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','1','-subj','/CN=127.0.0.1',
                            '-addext','subjectAltName=IP:127.0.0.1','-keyout',str(key),'-out',str(cert)],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            for label in ('public','editor'):
                folder=work/label;folder.mkdir()
                (folder/'index.html').write_text(f'<!doctype html><html lang="ru"><head><title>{label}</title></head><body data-fixture="{label}"><div id="app"></div></body></html>')
            for d in ('client','proxy','fastcgi','uwsgi','scgi'): (work/d).mkdir()
            config=work/'nginx.conf'; routing=ROOT/'docs/nginx-editor-entry.conf'
            proxy_headers='proxy_set_header Host $http_host; proxy_set_header X-Forwarded-Proto https; proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;'
            config.write_text(f'''pid {work}/nginx.pid;
error_log {work}/nginx.log;
worker_processes 1;
events {{ worker_connections 128; }}
http {{
 access_log off;
 client_body_temp_path {work}/client;
 proxy_temp_path {work}/proxy;
 fastcgi_temp_path {work}/fastcgi;
 uwsgi_temp_path {work}/uwsgi;
 scgi_temp_path {work}/scgi;
 upstream logos_public_backend {{ server 127.0.0.1:{public_port}; }}
 upstream logos_editor_backend {{ server 127.0.0.1:{editor_port}; }}
 server {{
  listen 127.0.0.1:{tls_port} ssl;
  ssl_certificate {cert}; ssl_certificate_key {key};
  location ^~ /api/public/v1/sites/logos/ {{ proxy_pass http://logos_public_backend; {proxy_headers} }}
  location ^~ /api/editor/ {{ proxy_pass http://logos_editor_backend; {proxy_headers} }}
  location ^~ /api/ {{ return 404; }}
  location ^~ /static/ {{ proxy_pass http://logos_public_backend; {proxy_headers} }}
  location ^~ /logos-editor-assets/ {{ return 200 "legacy asset fixture"; }}
  location / {{ proxy_pass http://logos_public_backend; {proxy_headers} }}
  include {routing};
 }}
}}''')
            subprocess.run(['nginx','-t','-p',str(work),'-c',str(config)],check=True)
            nginx=subprocess.Popen(['nginx','-p',str(work),'-c',str(config),'-g','daemon off;'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL);processes.append(nginx)
            def backend(label,port,dynamic=False):
                env={**os.environ,'LOGOS_FRONTEND_DIST':str(work/label),'LOGOS_FRONTEND_EDITOR':'1' if label=='editor' else '0',
                     'LOGOS_EDITOR_ORIGIN':origin if label=='editor' else '', 'LOGOS_EDITOR_PATH':old,
                     'LOGOS_EDITOR_DYNAMIC_PATH':'1' if dynamic else '0','SERVER_HTTP_PROTOCOL':'https://','SERVER_ADDR':'127.0.0.1','SERVER_PORT':str(tls_port),
                     'FRONTEND_HTTP_PROTOCOL':'https://','FRONTEND_ADDR':'127.0.0.1','FRONTEND_PORT':str(tls_port)}
                log=(work/(label+str(dynamic)+'.log')).open('wb')
                proc=subprocess.Popen([sys.executable,'-m','uvicorn','app:app','--host','127.0.0.1','--port',str(port),'--proxy-headers','--forwarded-allow-ips','127.0.0.1'],cwd=ROOT,env=env,stdout=log,stderr=subprocess.STDOUT);log.close();processes.append(proc);return proc
            pub_proc=backend('public',public_port); ed_proc=backend('editor',editor_port)
            def call(path, expected=None, method='GET', payload=None, headers=None):
                opener=build_opener(ProxyHandler({}),NoRedirect(),HTTPSHandler(context=ssl.create_default_context(cafile=str(cert))))
                h=dict(headers or {}); data=None
                if payload is not None: data=json.dumps(payload).encode();h['Content-Type']='application/json'
                try: result=opener.open(Request(origin+path,method=method,headers=h,data=data),timeout=10)
                except HTTPError as exc: result=exc
                with result:
                    if expected is not None:self.assertEqual(result.status,expected,(method,path,result.status))
                    self.assertIsNone(result.headers.get('Location'))
                    return result.status,result.read(),result.headers
            def wait(path):
                for _ in range(40):
                    try:
                        if call(path)[0]==200:return
                    except (URLError,TimeoutError):pass
                    time.sleep(.25)
                self.fail('HTTPS startup failed: '+path)
            wait('/');wait(old)
            def public_menu(private_paths):
                _,response,_=call('/api/public/v1/sites/logos/settings',200)
                menu=json.loads(response)['settings']['menu']
                rubric_link={'label':'Рубрика Nginx стенда','path':'/catalog/'+slug}
                self.assertIn(rubric_link,menu);self.assertEqual(menu.count(rubric_link),1)
                self.assertNotIn('/catalog/'+child_slug,[r['path'] for r in menu]);self.assertNotIn('/catalog/'+hidden_slug,[r['path'] for r in menu])
                for path in ('/','/catalog','/materials','/catalog/'+slug):
                    _,body,_=call(path,200);nav=MainNavigation(body)
                    self.assertEqual(nav.count,1);self.assertEqual(nav.links,menu)
                    for private in private_paths:self.assertNotIn(private.encode(),body)
                for private in private_paths:self.assertNotIn(private.encode(),response)
                return menu
            first_menu=public_menu((old,))
            api='/api/editor';same={'Origin':origin}
            def login(uid):
                _,_,h=call(api+'/session/password',204,'POST',{'login':'fixture-'+uid.hex,'password':password},same)
                token=SimpleCookie(h['Set-Cookie'])['__Secure-logos-editor'];return {**same,'Cookie':token.key+'='+token.value}
            ah=login(admin);eh=login(editor)
            endpoint=api+'/settings/entry'
            self.assertEqual(json.loads(call(endpoint,200,headers=ah)[1]),{'enabled':False,'path':old,'version':None})
            call(endpoint,409,'PUT',{'path':paths[0],'expected_version':1,'confirm':True},ah)
            call(endpoint,403,headers=eh);call(endpoint,401,headers=same);call(endpoint,403,headers={'Origin':'https://outside.invalid'})
            stop(ed_proc)
            # Unseeded dynamic backend must refuse startup, not show the static path.
            bad=backend('editor',editor_port,True);bad.wait(timeout=20);self.assertNotEqual(bad.returncode,0)
            self.assertIn('Dynamic editor entry is not initialized or unavailable',(work/'editorTrue.log').read_text())
            with Session(engine) as db,db.begin():self.assertEqual(initialize_entry(db,old,static_url='/static'),1)
            ed_proc=backend('editor',editor_port,True);wait(old)
            self.assertEqual(Meta(call(old,200)[1]).values['logos-editor-entry-path'],old)
            self.assertEqual(MainNavigation(call(old,200)[1]).count,0)
            self.assertEqual(public_menu((old,)),first_menu)
            self.assertEqual(json.loads(call(endpoint,200,headers=ah)[1]),{'enabled':True,'path':old,'version':1})
            def qr(path):
                _,body,h=call(api+'/session/qr',201,'POST',{},same);v=json.loads(body);qr_ids.append(v['id'])
                expected=qrcode.QRCode(box_size=8,border=4,image_factory=SvgPathFillImage);expected.add_data(origin+path+'#qr='+v['id'])
                self.assertEqual(v['image'],'data:image/svg+xml;base64,'+base64.b64encode(expected.make_image().to_string()).decode())
                cookie=SimpleCookie(h['Set-Cookie'])['__Secure-logos-qr'];return v['id'],{**same,'Cookie':cookie.key+'='+cookie.value}
            old_qr,_=qr(old)
            # Neither spoofed origin, missing confirmation, unknown fields nor reserved paths may write.
            for bad_path in ('/catalog','/api','/static','/logos-editor-assets','/nested/path','/foo%2fbar','https://outside.invalid'):
                call(endpoint,422,'PUT',{'path':bad_path,'expected_version':1,'confirm':True},ah)
            call(endpoint,422,'PUT',{'path':paths[0],'expected_version':1,'confirm':False},ah)
            call(endpoint,403,'PUT',{'path':paths[0],'expected_version':1,'confirm':True},{**ah,'Origin':'https://outside.invalid'})
            call(endpoint,403,'PUT',{'path':paths[0],'expected_version':1,'confirm':True},eh)
            def change(path):return call(endpoint,None,'PUT',{'path':path,'expected_version':1,'confirm':True},ah)
            with ThreadPoolExecutor(2) as pool:results=list(pool.map(change,paths))
            self.assertEqual(sorted(r[0] for r in results),[200,409]);active=json.loads(next(r[1] for r in results if r[0]==200))['path']
            self.assertEqual(json.loads(call(endpoint,200,headers=ah)[1]),{'enabled':True,'path':active,'version':2})
            call(endpoint,409,'PUT',{'path':active,'expected_version':1,'confirm':True},ah)
            self.assertEqual(json.loads(call(endpoint,200,'PUT',{'path':active,'expected_version':2,'confirm':True},ah)[1])['version'],2)
            uid=str(uuid4())
            for suffix in ('','/','/settings','/categories','/collections','/drafts/'+uid):
                _,body,h=call(active+suffix,200);self.assertEqual(Meta(body).values['logos-editor-entry-path'],active)
                self.assertIn(b'data-fixture="editor"',body);self.assertEqual(h['Cache-Control'],'no-store');self.assertEqual(h['X-Robots-Tag'],'noindex, nofollow')
                self.assertEqual(MainNavigation(body).count,0);self.assertNotIn(('/catalog/'+slug).encode(),body)
                call(active+suffix,200,method='HEAD')
                _,body,h=call(old+suffix,404);self.assertNotIn(active.encode(),body);self.assertNotIn(b'data-fixture="editor"',body)
            for p in ('/','/catalog','/robots.txt','/sitemap.xml','/api/public/v1/sites/logos/settings'):
                _,body,_=call(p,200);self.assertNotIn(active.encode(),body);self.assertNotIn(b'data-fixture="editor"',body)
            self.assertEqual(public_menu((old,active)),first_menu)
            for p in ('/catalog/no-such-fixture','/api/unknown','/api/editor/unknown','/api/public/v1/sites/logos/unknown','/logos-editor-assets','/static/no-such-fixture','/some-unknown-route',active+'/unknown',active+'/drafts/invalid'):
                _,body,_=call(p,404);self.assertNotIn(active.encode(),body);self.assertNotIn(b'data-fixture="editor"',body)
            self.assertEqual(call('/logos-editor-assets/settings',200)[1],b'legacy asset fixture')
            call(active,403,'POST',{},same);call(api+'/me',401,headers=same);call(api+'/me',403,headers={'Origin':'https://outside.invalid'})
            self.assertEqual(json.loads(call(api+'/me',200,headers=ah)[1])['uid'],str(admin))
            self.assertEqual(json.loads(call(api+'/me',200,headers=eh)[1])['uid'],str(editor))
            qr_id,bh=qr(active);call(api+'/session/qr/approve',204,'POST',{'id':qr_id},ah);call(api+'/session/qr/finish',204,'POST',{'id':qr_id},bh)
            with engine.begin() as conn:
                audits=conn.execute(text("SELECT action FROM editor_admin_audit WHERE actor_uid=:a AND action LIKE 'entry:%'"),{'a':admin}).scalars().all();self.assertEqual(audits,['entry:change'])
                # Simulate the setting/store being unavailable without stopping shared PostgreSQL.
                conn.execute(text('ALTER TABLE editor_entry_settings RENAME TO editor_entry_settings_unavailable'))
            try:
                call(active,503);call(old,503);call(endpoint,503,headers=ah);call(api+'/session/qr',503,'POST',{},same)
                call('/',200);call('/catalog',200)
                self.assertEqual(public_menu((old,active)),first_menu)
            finally:
                with engine.begin() as conn:conn.execute(text('ALTER TABLE editor_entry_settings_unavailable RENAME TO editor_entry_settings'))
            with Session(engine) as db,db.begin():recover_entry(db,admin,old,2,static_url='/static')
            call(old,200);call(active,404);self.assertEqual(json.loads(call(api+'/me',200,headers=ah)[1])['uid'],str(admin))
            self.assertEqual(MainNavigation(call(old,200)[1]).count,0)
            self.assertEqual(public_menu((old,active)),first_menu)
            for proc in reversed(processes):stop(proc)
