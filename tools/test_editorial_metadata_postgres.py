"""Versioned metadata over real isolated PostgreSQL and same-origin HTTPS."""
import json
import os
import ssl
from unittest import TestCase, skipUnless
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from uuid import uuid4

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from components.auth.editor_sessions import issue_after_verified_login

_DSN = os.getenv('LOGOS_EDITOR_TEST_DSN')
_ORIGIN = os.getenv('LOGOS_EDITOR_TEST_HTTPS')


@skipUnless(_DSN and _ORIGIN,'Requires isolated local PostgreSQL and HTTPS')
class MetadataHTTPContract(TestCase):
    def test_ordered_snapshots_remain_private_until_publication_and_restore(self):
        target = make_url(_DSN)
        self.assertEqual(target.host, '127.0.0.1')
        self.assertTrue(target.database.endswith('_test'))
        self.assertEqual(urlsplit(_ORIGIN).hostname, target.host)
        self.assertEqual(urlsplit(_ORIGIN).scheme, 'https')
        context = ssl.create_default_context(cafile=os.environ['LOGOS_EDITOR_TEST_CERT'])
        engine = create_engine(target)
        self.addCleanup(engine.dispose)
        uid, pub = uuid4(), uuid4()
        slug = f'metadata-{pub}'
        with Session(engine) as db, db.begin():
            db.execute(text("""INSERT INTO users(uid,phone,email,password,firstname,surname,patronymic,monc,holy_orders,role,user_image,status,register_date,is_deleted)
                VALUES(:id,:unique,:email,'fixture-only','Тест','Редактор','Тест',false,false,999,'fixture','offline',now(),false)"""),
                {'id':uid,'unique':str(uid),'email':f'{uid}@example.test'})
            db.execute(text('INSERT INTO editor_grants(user_uid) VALUES(:id)'),{'id':uid})
            db.execute(text("""INSERT INTO publications(id,slug,title,content,source_type,is_published,extra_data)
                VALUES(:id,:slug,'Документ','<p>Проверенный текст</p>','article',false,'{"legacy":"preserve"}'::jsonb)"""),{'id':pub,'slug':slug})
            token=issue_after_verified_login(db,uid)
        cookie=f"__Secure-logos-editor={token}"
        registry_ids={'authors':[],'sources':[]}
        def cleanup():
            with engine.begin() as conn:
                conn.execute(text('DELETE FROM publications WHERE id=:id'),{'id':pub})
                for kind,table_name in [('authors','editorial_authors'),('sources','editorial_sources')]:
                    for identifier in registry_ids[kind]:
                        conn.execute(text(f'DELETE FROM {table_name} WHERE id=:id'),{'id':identifier})
                conn.execute(text('DELETE FROM users WHERE uid=:id'),{'id':uid})
        self.addCleanup(cleanup)
        def call(method,path,status,payload=None,*,auth=True,origin=_ORIGIN):
            headers={'Sec-Fetch-Site':'same-origin'}
            if origin: headers['Origin']=origin
            if auth and cookie: headers['Cookie']=cookie
            data=None
            if payload is not None:
                data=json.dumps(payload,ensure_ascii=False).encode();headers['Content-Type']='application/json'
            try:
                result=urlopen(Request(_ORIGIN+path,method=method,data=data,headers=headers),context=context,timeout=5)
            except HTTPError as exc:
                result=exc
            with result:
                body=result.read()
                self.assertEqual(result.status,status,body[:300])
                if path.startswith('/api/editor/'):
                    self.assertEqual(result.headers['Cache-Control'],'no-store')
                return (json.loads(body) if body else None),result.headers
        base='/api/editor/registry/'
        author_fields={'name':'Автор А','biography':'Подтверждённая биография'}
        source_fields={'description':'Издание А','url':'https://example.test/document','archive_reference':'Ф. 1, оп. 2, д. 3, л. 4'}
        call('GET',base+'authors',401,auth=False)
        call('POST',base+'authors',403,author_fields,origin='https://invalid.test')
        call('POST',base+'sources',422,source_fields|{'url':'javascript:invalid'})
        call('POST',base+'sources',422,source_fields|{'url':'https://user:pass@example.test/document'})
        def create(kind,fields):
            row=call('POST',base+kind,201,fields)[0]; registry_ids[kind].append(row['id']); return row
        a=create('authors',author_fields); b=create('authors',{'name':'Автор Б','biography':'Второй автор'})
        private=create('authors',{'name':'Закрытый автор','biography':'Не публиковать'})
        first=create('sources',source_fields); second=create('sources',{'description':'Издание Б','url':'','archive_reference':'Л. 7'})
        public='/api/public/v1/sites/logos'; draft=f'/api/editor/drafts/{pub}'; article=public+'/publications/'+slug
        call('GET',public+'/authors/'+private['id'],404,auth=False)
        call('GET',article,404,auth=False)
        payload={'author_ids':[b['id'],a['id']],'source_ids':[second['id'],first['id']],'abstract':'Аннотация','keywords':['история','архив']}
        def metadata(version,state,fields,status=200):
            return call('POST',draft+'/lifecycle',status,{'operation':'metadata','expected_version':version,'expected_state_version':state,'metadata':fields})[0]
        v1=metadata(0,0,payload)
        self.assertEqual(v1['version'],1)
        self.assertEqual([x['id'] for x in v1['metadata']['authors']],payload['author_ids'])
        self.assertEqual([x['id'] for x in v1['metadata']['bibliography']],payload['source_ids'])
        call('GET',public+'/authors/'+a['id'],404,auth=False)
        metadata(0,0,payload,409)
        metadata(1,0,payload|{'author_ids':[a['id'],a['id']]},422)
        publish=lambda version,state: call('POST',draft+'/publish',200,{'expected_version':version,'expected_state_version':state})[0]
        from urllib.parse import urlencode
        search=public+'/publications?'
        self.assertEqual(call('GET',search+urlencode({'q':'история архив'}),200,auth=False)[0]['pagination']['total'],0)
        publish(1,0)
        old=call('GET',article,200,auth=False)[0]['item']
        self.assertEqual(old['data']['data'],v1['metadata'])
        self.assertEqual(old['excerpt'],'Аннотация')
        self.assertTrue(old['edition_published_at'])
        listing=call('GET',public+'/authors/'+a['id'],200,auth=False)[0]
        self.assertEqual(listing['author']['name'],'Автор А')
        self.assertEqual(listing['pagination']['total'],1)
        found=call('GET',search+urlencode({'q':'история архив','author':a['id']}),200,auth=False)[0]
        self.assertEqual([x['slug'] for x in found['items']],[slug])
        self.assertTrue(any(x['highlight'] for x in found['items'][0]['excerpt_parts']))
        self.assertEqual(call('GET',search+urlencode({'q':'Закрытый автор'}),200,auth=False)[0]['pagination']['total'],0)
        call('PUT',base+'authors/'+a['id'],200,author_fields|{'name':'Автор А уточнённый','expected_version':1})
        call('PUT',base+'authors/'+a['id'],409,author_fields|{'expected_version':1})
        call('PUT',base+'sources/'+first['id'],200,source_fields|{'description':'Издание А уточнённое','expected_version':1})
        self.assertEqual(call('GET',article,200,auth=False)[0]['item'],old)
        v2=metadata(1,1,payload|{'abstract':'Новая аннотация'})
        self.assertEqual(v2['metadata']['authors'],v1['metadata']['authors'])
        self.assertEqual(v2['metadata']['bibliography'],v1['metadata']['bibliography'])
        self.assertEqual(call('GET',article,200,auth=False)[0]['item'],old)
        metadata(2,1,payload|{'author_refresh':{a['id']:1}},422)
        v3=metadata(2,1,payload|{'author_refresh':{a['id']:2},'source_refresh':{first['id']:2},'source_ids':[first['id'],second['id']]})
        self.assertEqual(v3['metadata']['authors'][1]['name'],'Автор А уточнённый')
        self.assertEqual(v3['metadata']['bibliography'][0]['description'],'Издание А уточнённое')
        self.assertEqual(call('GET',article,200,auth=False)[0]['item'],old)
        publish(3,1)
        latest=call('GET',article,200,auth=False)[0]['item']
        self.assertEqual(latest['published_at'],old['published_at'])
        self.assertNotEqual(latest['edition_published_at'],old['edition_published_at'])
        self.assertEqual(latest['data']['data'],v3['metadata'])
        call('POST',draft+'/lifecycle',200,{'operation':'withdraw','expected_version':3,'expected_state_version':2})
        publish(3,3)
        self.assertEqual(call('GET',article,200,auth=False)[0]['item']['edition_published_at'],latest['edition_published_at'])
        latest=call('GET',article,200,auth=False)[0]['item']
        restored=call('POST',draft+'/lifecycle',200,{'operation':'restore_version','expected_version':3,'expected_state_version':4,'version':1})[0]
        self.assertEqual(restored['metadata'],v1['metadata'])
        self.assertEqual(call('GET',article,200,auth=False)[0]['item'],latest)
        hist=call('GET',draft+'/revisions/3',200)[0]
        restored_draft=call('PUT',draft,200,{'expected_version':restored['version'],'title':hist['title'],'content':hist['content'],'restore_metadata_version':3})[0]
        self.assertEqual(restored_draft['metadata'],v3['metadata'])
        with engine.connect() as conn:
            snapshots=conn.execute(text('SELECT version,editorial_metadata FROM publication_published_revisions WHERE publication_id=:id ORDER BY version'),{'id':pub}).all()
            self.assertEqual(snapshots,[(1,v1['metadata']),(3,v3['metadata'])])
            self.assertEqual(conn.scalar(text('SELECT extra_data FROM publications WHERE id=:id'),{'id':pub}),{'legacy':'preserve'})
        # L15/L17/L18: only explicitly reviewed version links are readable.
        target_id=uuid4()
        with engine.begin() as conn:
            conn.execute(text("INSERT INTO publications(id,slug,title,content,source_type,is_published,published_at) VALUES(:id,:slug,'Другой материал','<p>Тест</p>','article',true,now())"),{'id':target_id,'slug':slug+'-target'})
        self.addCleanup(lambda: self._remove_fixture_target(engine,target_id))
        relationships={"related_ids":[str(target_id)],"cycle_title":"Цикл","cycle_ids":[str(pub),str(target_id)],
                       "terms":[{"term":"Синтетический термин","definition":"Определение только для стенда"}],
                       "genealogy":[{"label":"Персона (тест)","url":"https://genealogiya-i-cerkov.ru/people/fixture-only","confirmed":True}]}
        change=payload|{'relationships':relationships}
        v4=metadata(restored_draft['version'],4,change)
        self.assertNotIn('relationships',call('GET',article,200,auth=False)[0]['item'])
        dictionary=public+'/dictionary?'+urlencode({'q':'Синтетический термин'})
        self.assertEqual(call('GET',dictionary,200,auth=False)[0]['pagination']['total'],0)
        metadata(v4['version'],4,{**change,'relationships':{**relationships,'genealogy':[{'label':'Test','url':'https://example.test/people/not-authorized','confirmed':True}]}},422)
        publish(v4['version'],4)
        rel=call('GET',article,200,auth=False)[0]['item']['relationships']
        self.assertEqual([x['id'] for x in rel['cycle']['items']],[str(pub),str(target_id)])
        self.assertEqual(rel['related_materials'][0]['title'],'Другой материал')
        self.assertEqual(rel['genealogy'][0]['url'],relationships['genealogy'][0]['url'])
        self.assertEqual(call('GET',dictionary,200,auth=False)[0]['items'][0]['article']['slug'],slug)
        with engine.begin() as conn:
            conn.execute(text("UPDATE publications SET is_published=false WHERE id=:id"),{'id':target_id})
        rel=call('GET',article,200,auth=False)[0]['item']['relationships']
        self.assertEqual(rel['related_materials'],[])
        self.assertEqual([x['id'] for x in rel['cycle']['items']],[str(pub)])
        call('POST',draft+'/lifecycle',200,{'operation':'withdraw','expected_version':v4['version'],'expected_state_version':5})
        self.assertEqual(call('GET',dictionary,200,auth=False)[0]['pagination']['total'],0)
        call('GET',article,404,auth=False)
        call('GET',public+'/authors/'+a['id'],404,auth=False)
        # R03: maximum count and length of real Cyrillic dictionary entries,
        # together with the other metadata fields, must fit the documented UTF-8 budget.
        current=call('GET',draft,200)[0]
        big_terms=[{'term':f'Термин {i:02d}', 'definition':'я'*2000} for i in range(24)]
        big=payload|{'abstract':'я'*2000,'keywords':[f'Ключ {i:02d}'+'я'*72 for i in range(24)],
                     'relationships':relationships|{'terms':big_terms}}
        saved=metadata(current['version'],current['state_version'],big)
        self.assertEqual(len(saved['metadata']['relationships']['terms']),24)
        self.assertEqual(saved['metadata']['relationships']['terms'][-1]['definition'],'я'*2000)
        persisted=call('GET',draft,200)[0]
        self.assertEqual(persisted['metadata'],saved['metadata'])
        self.assertEqual(persisted['version'],saved['version'])
        too_big=big|{'relationships':relationships|{'terms':[{'term':'Тест','definition':'я'*150000}]}}
        metadata(saved['version'],saved['state_version'],too_big,413)
        self.assertEqual(call('GET',draft,200)[0],persisted)

    @staticmethod
    def _remove_fixture_target(engine, target_id):
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM publications WHERE id=:id"),{'id':target_id})
