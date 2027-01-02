"""M13.5.2 actual HTTPS/PostgreSQL L07 source-origin receipts, synthetic only."""
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import BytesIO
from unittest import TestCase
from urllib.error import HTTPError
from urllib.request import build_opener,HTTPSHandler,ProxyHandler,Request
from urllib.parse import urlsplit
from uuid import uuid4,UUID
import json,os,ssl,subprocess,tempfile
from pathlib import Path
from PIL import Image
from sqlalchemy import create_engine,text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from sqlalchemy.exc import DBAPIError
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from components.auth.editor_sessions import issue_after_verified_login
from components.editorial_markdown import convert_markdown

def sha(raw):return sha256(raw).hexdigest()

class ArticleOrigins(TestCase):
    def test_exact_l07_atomic_origin_after_expiry_conflict_acl_and_backup(self):
        target=make_url(os.environ['LOGOS_EDITOR_TEST_DSN']);origin=os.environ['LOGOS_EDITOR_TEST_HTTPS']
        self.assertEqual(target.host,'127.0.0.1');self.assertTrue(target.database.endswith('_test'))
        self.assertEqual((urlsplit(origin).scheme,urlsplit(origin).hostname),('https','127.0.0.1'))
        engine=create_engine(target);self.addCleanup(engine.dispose)
        script=ScriptDirectory.from_config(Config('alembic.ini'));head=script.get_current_head()
        self.assertIn('logos_0034_article_import_origin',[r.revision for r in script.iterate_revisions(head,'base')])
        owners=[uuid4() for _ in range(3)];prefix='m1352-'+uuid4().hex[:12];category=None
        with Session(engine) as db,db.begin():
            tokens=[]
            for who,role in zip(owners,['admin','admin','editor']):
                db.execute(text("""INSERT INTO users(uid,phone,email,password,firstname,surname,patronymic,
                monc,holy_orders,role,user_image,status,register_date,is_deleted) VALUES(:id,:phone,:email,
                'fixture-only','Стенд','','',false,false,999,'fixture','offline',now(),false)"""),
                {'id':who,'phone':str(who),'email':f'{who}@example.test'})
                db.execute(text('INSERT INTO editor_grants(user_uid,editor_role) VALUES(:id,:role)'),{'id':who,'role':role})
                tokens.append(issue_after_verified_login(db,who))
        def cleanup():
            with engine.begin() as conn:
                args={'owners':owners,'prefix':prefix+'-%'}
                conn.execute(text('DELETE FROM research_article_import_origins WHERE owner_uid=ANY(:owners)'),args)
                conn.execute(text('DELETE FROM editor_article_imports WHERE owner_uid=ANY(:owners)'),args)
                conn.execute(text('DELETE FROM editor_article_import_cancellations WHERE owner_uid=ANY(:owners)'),args)
                conn.execute(text('DELETE FROM publications WHERE slug LIKE :prefix'),args)
                conn.execute(text('DELETE FROM media_assets WHERE original_name LIKE :prefix'),args)
                if category:conn.execute(text('DELETE FROM categories WHERE id=:id'),{'id':UUID(category)})
                conn.execute(text('DELETE FROM users WHERE uid=ANY(:owners)'),args)
        self.addCleanup(cleanup)
        route='/api/editor/article-imports';public='/api/public/v1/sites/logos/publications/'
        def call(method,path,expected,body=None,who=0,actor='default',raw=None,mime=None,request_origin=origin):
            headers={'Origin':request_origin,'Cookie':'__Secure-logos-editor='+tokens[who]}
            if path.startswith(route):
                if actor=='default':actor=str(owners[who])
                if actor is not None:headers['X-Logos-Import-Actor']=actor
            if body is not None:raw=json.dumps(body).encode();mime='application/json'
            if mime:headers['Content-Type']=mime
            opener=build_opener(ProxyHandler({}),HTTPSHandler(context=ssl.create_default_context(cafile=os.environ['LOGOS_EDITOR_TEST_CERT'])))
            try:response=opener.open(Request(origin+path,method=method,data=raw,headers=headers),timeout=30)
            except HTTPError as exc:response=exc
            with response:
                data=response.read();self.assertIn(response.status,expected if isinstance(expected,tuple) else (expected,),(method,path,response.status,data[:160]))
                return json.loads(data) if response.headers.get('Content-Type','').startswith('application/json') else data
        command.downgrade(Config('alembic.ini'),'logos_0033_markdown_notes');command.upgrade(Config('alembic.ini'),'head')
        category=call('POST','/api/editor/categories',201,{'slug':prefix+'-rubric','title':'Стендовая рубрика','parent_id':None})['id']
        def counts():
            with engine.connect() as conn:
                args={'owners':owners,'prefix':prefix+'-%'}
                return tuple(conn.execute(text(sql),args).scalar_one() for sql in [
                    'SELECT count(*) FROM research_article_import_origins WHERE owner_uid=ANY(:owners)',
                    'SELECT count(*) FROM publications WHERE slug LIKE :prefix',
                    'SELECT count(*) FROM media_assets WHERE original_name LIKE :prefix',
                    'SELECT count(*) FROM editor_article_imports WHERE owner_uid=ANY(:owners)'])
        def packet(key,fmt='html',media=False):
            images=[];raw_images={}
            if fmt=='html':
                raw='<h2 id="chapter">Синтетический раздел</h2><p><a href="#chapter">Назад</a></p>'
                if media:
                    b=BytesIO();Image.new('RGB',(16,12),(30,70,100)).save(b,'PNG');data=b.getvalue()
                    for i in ('i1','i2'):
                        images.append({'key':i,'name':prefix+'-'+key+'-'+i+'.png','mime_type':'image/png','size_bytes':len(data),'sha256':sha(data)})
                        raw_images[i]=data;raw+=f'<figure><img src="/api/editor/import-media/{i}" alt="Иллюстрация {i}"><figcaption>Подпись</figcaption></figure>'
                canonical=raw
            elif fmt=='markdown':
                raw='# Раздел\r\n\r\nСноска [^a].\r\n\r\n[^a]: Источник.\r\n';canonical,_=convert_markdown(raw)
            else:
                raw='Синтетика\r\nСтрока & текст';canonical='<p>Синтетика<br>Строка &amp; текст</p>'
            return {'uid':str(uuid4()),'slug':prefix+'-'+key,'title':'Синтетический текст','category_id':category,
                'content':canonical,'images':images,'origin':{'provider':'local','document_key':'origin-private-'+prefix,'tab_key':key,'logical_role':'article',
                    'source_revision':'r1','format':fmt,'original':raw,'source_sha256':sha(raw.encode()),'canonical_sha256':sha(canonical.encode())}},raw_images
        def plan(value,who=0):
            return call('POST',route+'/origin-preview',200,{k:v for k,v in value.items() if k!='origin_preview_token'},who=who)
        def begin(value):
            proposed=plan(value);self.assertEqual(proposed['state'],'new');value['origin_preview_token']=proposed['preview_token']
            return call('POST',route,201,value)
        value,files=packet('html',media=True);initial=counts();proposed=plan(value);self.assertEqual(proposed['state'],'new');self.assertEqual(counts(),initial);self.assertIsNone(proposed['publication_id'])
        stale=call('POST',route+'/origin-preview',409,value,who=1,actor=str(owners[0]));self.assertEqual(stale['code'],'import_actor_mismatch')
        self.assertEqual(call('POST',route+'/origin-preview',422,value,actor=None)['code'],'import_actor_required')
        call('POST',route+'/origin-preview',403,value,who=2)
        call('POST',route+'/origin-preview',403,value,request_origin='https://example.test')
        altered=deepcopy(value);altered['origin']['source_sha256']='0'*64;call('POST',route+'/origin-preview',422,altered)
        altered=deepcopy(value);altered['content']+='<p>Mismatch</p>';call('POST',route+'/origin-preview',422,altered)
        altered=deepcopy(value);altered['origin']['canonical_sha256']='0'*64;call('POST',route+'/origin-preview',422,altered)
        self.assertEqual(counts(),initial)
        # Exact token bound to the owner and requested metadata.
        value['origin_preview_token']=proposed['preview_token'];wrong=deepcopy(value);wrong['title']='Changed title'
        call('POST',route,409,wrong);call('POST',route,409,value,who=1)
        self.assertEqual(counts(),initial)
        state=call('POST',route,201,value);uid=value['uid'];self.assertEqual(state['status'],'uploading')
        # Pending source quota/reservation is private; migration must not
        # silently remove the pending feature while these bytes exist.
        with self.assertRaises(DBAPIError):command.downgrade(Config('alembic.ini'),'logos_0033_markdown_notes')
        with engine.connect() as conn:self.assertEqual(conn.scalar(text('SELECT version_num FROM alembic_version')),head)
        self.assertEqual(counts(),(initial[0],initial[1],initial[2],initial[3]+1))
        self.assertEqual(call('POST',route,200,value),state)
        entry=route+'/'+uid
        call('POST',entry+'/complete',409);call('GET',route+'/origins/'+uid+'/original',404)
        for key,data in files.items():
            call('PUT',entry+'/images/'+key,200,raw=data,mime='image/png')
        self.assertEqual(counts(),(initial[0],initial[1],initial[2],initial[3]+1))
        # Two exact concurrent completes yield one v1 and one provenance.
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes=list(pool.map(lambda _:call('POST',entry+'/complete',200),range(2)))
        self.assertEqual(outcomes[0],outcomes[1]);self.assertEqual(outcomes[0]['version'],1)
        self.assertEqual(counts(),(initial[0]+1,initial[1]+1,initial[2]+2,initial[3]+1))
        call('GET',public+value['slug'],404)
        original=call('GET',route+'/origins/'+uid+'/original',200);self.assertEqual(original['original'],value['origin']['original']);self.assertEqual(original['source_sha256'],value['origin']['source_sha256']);self.assertEqual(original['publication_id'],uid);self.assertEqual(original['request_fingerprint'],proposed['request_fingerprint'])
        call('GET',route+'/origins/'+uid+'/original',404,who=1)
        call('GET',route+'/origins/'+uid+'/original',403,who=2)
        call('GET',route+'/origins/'+uid+'/original',409,who=1,actor=str(owners[0]))
        with engine.begin() as conn:
            receipt=conn.execute(text('SELECT * FROM research_article_import_origins WHERE publication_id=:id'),{'id':uid}).mappings().one()
            self.assertEqual(bytes(receipt['original']),value['origin']['original'].encode());self.assertEqual(receipt['canonical_sha256'],value['origin']['canonical_sha256'])
            self.assertEqual(receipt['target_version'],1)
            for item in receipt['image_manifest']:
                self.assertEqual(item['sha256'],sha(files[item['key']]))
                stage=next(x for x in outcomes[0]['images'] if x['key']==item['key'])
                self.assertEqual(item['asset_id'],stage['asset_id']);self.assertEqual(item['normalized_sha256'],stage['normalized_sha256'])
            conn.execute(text("UPDATE editor_article_imports SET expires_at=now()-interval '1 second' WHERE id=:id"),{'id':uid})
        call('GET',entry,404)
        # Durable same-origin receipt after 24h staging retention, even a new
        # client UID must not create another article or replace content.
        repeated=deepcopy(value);repeated['uid']=str(uuid4());found=plan(repeated)
        self.assertEqual((found['state'],found['publication_id'],found['target_version'],found['current_version']),('already_imported',uid,1,1))
        self.assertEqual(plan(repeated,who=1)['state'],'new')
        repeated['origin_preview_token']=found['preview_token'];call('POST',route,409,repeated)
        conflict=deepcopy(repeated);conflict['origin']['source_revision']='r2';self.assertEqual(plan(conflict)['state'],'origin_conflict')
        # Manual edit advances real saved draft. The immutable receipt still
        # points to v1; no automatic overwrite or new creation.
        rev=call('GET','/api/editor/drafts/'+uid,200)
        updated=call('PUT','/api/editor/drafts/'+uid,200,{'expected_version':1,'title':rev['title'],'content':rev['content']+'<p>Manual</p>'})
        self.assertEqual(updated['version'],2)
        found=plan(value);self.assertEqual((found['target_version'],found['current_version']),(1,2))
        # Current ownership restriction persists after original actor changed.
        with engine.begin() as conn:conn.execute(text('UPDATE publications SET owner_uid=:other WHERE id=:id'),{'other':owners[1],'id':uid})
        found=plan(value);self.assertEqual(found['reason'],'current_owner_changed');self.assertIsNone(found['publication_id'])
        call('GET',route+'/origins/'+uid+'/original',404)
        call('GET',route+'/origins/'+uid+'/original',404,who=1)
        with engine.begin() as conn:conn.execute(text('UPDATE publications SET owner_uid=:owner WHERE id=:id'),{'owner':owners[0],'id':uid})
        # Explicit ordinary publication of a synthetic article is separate
        # from the import. The historical source receipt does not change.
        published=call('POST','/api/editor/drafts/'+uid+'/publish',200,{'expected_version':2,'expected_state_version':updated['state_version'],'include_images':True})
        public_value=call('GET',public+value['slug'],200)
        for hidden in ('canonical_sha256','source_sha256','source_revision','request_hash','request_fingerprint','image_manifest',value['origin']['document_key'],'/api/editor/import-media/'):
            self.assertNotIn(hidden,json.dumps(public_value))
        found=plan(value);self.assertEqual((found['target_version'],found['current_version'],found['published_version']),(1,2,2))
        archived=call('POST','/api/editor/drafts/'+uid+'/lifecycle',200,{'operation':'archive','expected_version':2,'expected_state_version':published['state_version']})
        self.assertEqual(archived['status'],'archived');self.assertTrue(plan(value)['archived']);self.assertEqual(plan(value)['target_version'],1)
        call('GET',public+value['slug'],404)

        # Other source formats exact raw bytes and deterministic canonical.
        for fmt in ('text','markdown'):
            other,_=packet(fmt,fmt);begin(other);call('POST',route+'/'+other['uid']+'/complete',200)
            result=call('GET',route+'/origins/'+other['uid']+'/original',200)
            self.assertEqual(result['original'],other['origin']['original']);self.assertEqual(result['canonical_sha256'],other['origin']['canonical_sha256'])
        # Cancel and incomplete failure leave no origin or article writes.
        collision,collision_files=packet('collision',media=True);begin(collision)
        for key,data in collision_files.items():call('PUT',route+'/'+collision['uid']+'/images/'+key,200,raw=data,mime='image/png')
        blocker=call('POST','/api/editor/drafts',201,{'uid':str(uuid4()),'slug':collision['slug'],'title':'Synthetic blocker','content':'<p>Block</p>','category_id':category},who=1)
        prior=counts();call('POST',route+'/'+collision['uid']+'/complete',409);self.assertEqual(counts(),prior)
        with engine.connect() as conn:
            self.assertTrue(conn.scalar(text('SELECT bool_and(image_bytes IS NOT NULL AND asset_id IS NULL) FROM editor_article_import_images WHERE import_id=:id'),{'id':collision['uid']}))
        call('POST',route+'/'+collision['uid']+'/cancel',200)
        self.assertEqual(plan(collision)['state'],'new')
        cancelled,_=packet('cancelled');second=deepcopy(cancelled);second['uid']=str(uuid4())
        for item in (cancelled,second):item['origin_preview_token']=plan(item)['preview_token']
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes=list(pool.map(lambda item:call('POST',route,(201,409),item),(cancelled,second)))
        winner=next(item for item in outcomes if item.get('status')=='uploading')
        self.assertEqual(sum(item.get('status')=='uploading' for item in outcomes),1)
        prior=counts();call('POST',route+'/'+winner['uid']+'/cancel',200)

        self.assertEqual(counts(),(prior[0],prior[1],prior[2],prior[3]-1));self.assertEqual(plan(cancelled)['state'],'new')
        with self.assertRaises(DBAPIError):command.downgrade(Config('alembic.ini'),'logos_0033_markdown_notes')
        with engine.connect() as conn:
            self.assertEqual(conn.scalar(text('SELECT version_num FROM alembic_version')),head)
            self.assertEqual(conn.scalar(text('SELECT count(*) FROM research_article_import_origins WHERE owner_uid=:id'),{'id':owners[0]}),3)
            self.assertEqual(conn.scalar(text('SELECT count(*) FROM publications WHERE slug LIKE :prefix AND is_published'),{'prefix':prefix+'-%'}),0)
        # Synthetic durable quota fixtures with actual valid v1 links and
        # exact original hashes. No request-limit/production-limit changes.
        from components.editorial_drafts import create_initial_draft
        from components import editorial_article_origins as provenance
        def fill(amounts,owner,label):
            ids=[]
            with Session(engine) as db,db.begin():
                for index,amount in enumerate(amounts):
                    raw='<p>'+'x'*(amount-7)+'</p>'
                    self.assertEqual(len(raw.encode()),amount)
                    seed=uuid4();ids.append(seed)
                    payload,unused=packet('quota-fill-'+label+'-'+str(index))
                    payload.update(uid=str(seed),content=raw)
                    payload['origin'].update(document_key=prefix+'-quota-'+label,tab_key='quota-'+str(index),original=raw,source_sha256=sha(raw.encode()),canonical_sha256=sha(raw.encode()))
                    prepared=provenance.prepare(payload)
                    draft,created=create_initial_draft(db,uid=str(seed),slug=payload['slug'],title=payload['title'],category_id=category,content=raw,owner_uid=owner)
                    self.assertTrue(created);self.assertEqual(draft.version,1)
                    provenance.finish(db,owner,seed,prepared,[])
            return ids
        def remove(ids):
            with engine.begin() as conn:
                conn.execute(text('DELETE FROM research_article_import_origins WHERE publication_id=ANY(:ids)'),{'ids':ids})
                conn.execute(text('DELETE FROM publications WHERE id=ANY(:ids)'),{'ids':ids})
        for count,amount in ((16,524288),(32,32)):
            ids=fill([amount]*count,owners[1],'owner');probe,_=packet('quota-probe');probe['origin_preview_token']=plan(probe,who=1)['preview_token']
            before=counts();self.assertEqual(call('POST',route,409,probe,who=1)['code'],'import_origin_quota');self.assertEqual(counts(),before)
            remove(ids[-1:]);self.assertEqual(call('POST',route,201,probe,who=1)['status'],'uploading')
            call('POST',route+'/'+probe['uid']+'/cancel',200,who=1)
            remove(ids[:-1])
        # Fill exactly the shared logical original-byte budget minus one real
        # pending import. A second owner is refused solely by that pending
        # reservation; cancel frees the bytes without creating an origin.
        quota_owners=[uuid4() for _ in range(4)]
        with engine.begin() as conn:
            for who in quota_owners:
                conn.execute(text("""INSERT INTO users(uid,phone,email,password,firstname,surname,patronymic,
                    monc,holy_orders,role,user_image,status,register_date,is_deleted) VALUES(:id,:phone,:email,
                    'fixture-only','Стенд','','',false,false,999,'fixture','offline',now(),false)"""),
                    {'id':who,'phone':str(who),'email':f'{who}@example.test'})
                conn.execute(text("INSERT INTO editor_grants(user_uid,editor_role) VALUES(:id,'admin')"),{'id':who})
        owners.extend(quota_owners)
        first,_=packet('global-reserve','text');second,_=packet('global-rival','text')
        self.assertEqual(len(first['origin']['original'].encode()),len(second['origin']['original'].encode()))
        with engine.connect() as conn:
            used=conn.scalar(text('SELECT coalesce(sum(original_size),0) FROM research_article_import_origins'))
        remaining=provenance.MAX_TOTAL_BYTES-used-len(first['origin']['original'].encode())
        global_ids=[]
        for i,who in enumerate(quota_owners):
            allowance=min(remaining,provenance.MAX_OWNER_BYTES);remaining-=allowance
            n,left=divmod(allowance,provenance.MAX_BYTES);amounts=[provenance.MAX_BYTES]*n
            if left:
                if left<7:
                    amounts[-1]-=7-left;amounts.append(7)
                else:amounts.append(left)
            global_ids.extend(fill(amounts,who,'global-bytes-'+str(i)))
        self.assertEqual(remaining,0)
        begin(first);second['origin_preview_token']=plan(second,who=1)['preview_token'];before=counts()
        self.assertEqual(call('POST',route,409,second,who=1)['code'],'import_origin_quota');self.assertEqual(counts(),before)
        call('POST',route+'/'+first['uid']+'/cancel',200)
        call('POST',route,201,second,who=1);call('POST',route+'/'+second['uid']+'/cancel',200,who=1)
        remove(global_ids)
        with engine.connect() as conn:remaining=provenance.MAX_TOTAL_RECEIPTS-conn.scalar(text('SELECT count(*) FROM research_article_import_origins'))
        global_ids=[]
        for i,who in enumerate(quota_owners):
            allowance=min(remaining,provenance.MAX_OWNER_RECEIPTS);remaining-=allowance;global_ids.extend(fill([32]*allowance,who,'global-count-'+str(i)))
        self.assertEqual(remaining,0)
        probe,_=packet('global-count-probe');probe['origin_preview_token']=plan(probe,who=1)['preview_token'];before=counts()
        self.assertEqual(call('POST',route,409,probe,who=1)['code'],'import_origin_quota');self.assertEqual(counts(),before)
        remove(global_ids[-1:]);call('POST',route,201,probe,who=1);call('POST',route+'/'+probe['uid']+'/cancel',200,who=1)
        remove(global_ids[:-1])
        print('M13.5.2 actual owner/global byte and count quota, pending reservation and release PASS')
        if os.environ.get('LOGOS_TEST_BACKUP_RESTORE')=='1':
            restored='logos_article_origin_'+uuid4().hex+'_test'
            admin=create_engine(target.set(database='postgres'),isolation_level='AUTOCOMMIT')
            env={**os.environ,'PGPASSWORD':target.password or ''}
            args=['-h',target.host,'-p',str(target.port),'-U',target.username]
            with tempfile.TemporaryDirectory(prefix='logos-article-origin-backup-') as tmp:
                dump=str(Path(tmp)/'fixture.dump')
                subprocess.run(['pg_dump',*args,'-Fc','-f',dump,target.database],env=env,check=True,timeout=60)
                with admin.connect() as c:c.exec_driver_sql('CREATE DATABASE '+restored)
                try:
                    subprocess.run(['pg_restore',*args,'--no-owner','--no-acl','--exit-on-error','-d',restored,dump],env=env,check=True,timeout=60)
                    clone=create_engine(target.set(database=restored))
                    try:
                        with clone.connect() as c,engine.connect() as actual:
                            sql=text('SELECT to_jsonb(o)::text FROM research_article_import_origins o WHERE owner_uid=:owner ORDER BY publication_id')
                            self.assertEqual(c.execute(sql,{'owner':owners[0]}).scalars().all(),actual.execute(sql,{'owner':owners[0]}).scalars().all())
                            self.assertEqual(c.scalar(text('SELECT version_num FROM alembic_version')),head)
                    finally:clone.dispose()
                finally:
                    with admin.connect() as c:c.exec_driver_sql('DROP DATABASE '+restored+' WITH (FORCE)')
                    admin.dispose()
            print('M13.5.2 actual full pg_dump/pg_restore exact immutable origin bytes and media bindings')
        cleanup();command.downgrade(Config('alembic.ini'),'logos_0033_markdown_notes');command.upgrade(Config('alembic.ini'),'head')
