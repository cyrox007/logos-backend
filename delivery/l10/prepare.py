#!/usr/bin/env python3
"""L10 pinned staging and migration helper. Runtime data remains root-private."""
import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import shutil
import subprocess
import tempfile
from urllib.parse import urlsplit
from html.parser import HTMLParser

BASE_BACKEND = '4314d945ab919f3e1e957aa04ea12af2a0d0f32c'
BASE_FRONTEND = '51d78cc088d1d3c3ca180ab670ea316561f4e77c'
OLD_REVISION = 'logos_0023_research_registry'
NEW_REVISION = 'logos_0029_note_transfer'
SHA = re.compile(r'[0-9a-f]{40}')
SHA256 = re.compile(r'[0-9a-f]{64}')
PART = re.compile(r'[A-Za-z0-9._-]+')
SCRATCH = re.compile(r'logos_l10_rehearsal_[0-9a-f]{16}')
ASSET_PREFIXES = {'js','css','img','fonts','favicon.ico'}
ENV_KEYS = ('DB_HOST','DB_PORT','DB_NAME','DB_USER','DB_PASSWORD','SERVER_HTTP_PROTOCOL',
            'SERVER_ADDR','SERVER_PORT','FRONTEND_HTTP_PROTOCOL','FRONTEND_ADDR','FRONTEND_PORT',
            'STATICS_DIRNAME','LOGOS_EDITOR_ORIGIN','LOGOS_EDITOR_PATH','LOGOS_EDITOR_DYNAMIC_PATH',
            'LOGOS_FRONTEND_DIST','LOGOS_FRONTEND_EDITOR','LOGOS_EXTERNAL_EDITOR_API')
PINNED_RELEASE = {'backend': '3dc1c6d7e0cdb3265a72f43c81d900bb3c2a8e61',
 'backend_chain': [{'head': '734f6f90185400250320c54e228cf3cead67a5c6',
                    'merge': 'e9bc73df72bc3ccc77fd8035e6958ab7e91e0de4',
                    'pr': 46,
                    'run': 53268462858},
                   {'head': '64223b671f6a3ca6b49865bdffb5b23ccf855034',
                    'merge': '481eb73e9a615ce80737a978f7789d25a024f869',
                    'pr': 48,
                    'run': 53270163408},
                   {'head': 'c4c79602c93ffddda0da20ffdd943f85d14aaadd',
                    'merge': '3fd9a29d4b82f2a4fd1c35f4b831e4c6e26d0111',
                    'pr': 50,
                    'run': 53273637490},
                   {'head': 'e0486fe27ce12f78552ab48781127ca487cad61d',
                    'merge': '837c2e94dbe64721e2dad12112e70ba9f1f71363',
                    'pr': 51,
                    'run': 53276193930},
                   {'head': '93f09ada94a335d8e66ef6def56d364e62e06c15',
                    'merge': 'f2fdb1e1081595087d856ee9739bf7e502f3ec35',
                    'pr': 49,
                    'run': 53284805804},
                   {'head': '622bf1e9258786442b53ed83c859ebb898994517',
                    'merge': '78aaec2e7e229987c5b9fbe13285b4610cbb1137',
                    'pr': 52,
                    'run': 53285919345},
                   {'head': '36a8c52a8e9730ea957241107131c4e03cc3cc24',
                    'merge': '3dc1c6d7e0cdb3265a72f43c81d900bb3c2a8e61',
                    'pr': 54,
                    'run': 53287354918}],
 'backend_tree': 'f800a194d5f97d4f2c6e4edcbeb4d7d008a6a72b',
 'contract_hashes': {'checks.sh': '9ac51a13c72eb6992128e6efc44fba056e4252d019ba26a8e0c8ba5adce1741e',
                     'migration-files.txt': '11fd8450069768156bc39961fe9127c0e5ea7cf992edcd075f077c8eb8b8b1b4',
                     'new-tables.txt': '31babe1626aac34234e850793bc59fc4497b94d7e19273140df7c6fd140ef1f8',
                     'schema-delta.jsonl': 'c06260aabd9f8fcb14ee39373061c949478de0b4b72a38f51d84e5e3bb836319'},
 'frontend': '2b9f00d80bf2ee1e22aee1a69c07d52bb247e94e',
 'frontend_chain': [{'head': '16294ea4fff07bfd08026a5bf8832e53b756de2e',
                     'merge': 'b5884a62bdc3e0819a44b138dd25b92a2561587c',
                     'pr': 43},
                    {'head': '05edc67f2afa0c2de12a28d4107e053ca2d468fb',
                     'merge': 'aa7cc58e4f3546b794993ad62e4ce99f6a2f583d',
                     'pr': 48},
                    {'head': 'b6b096d780fa701c7a43be81e4c45d5da4ae201d',
                     'merge': '746a8aaf35b58e6e9db736c02edc13314dcf55db',
                     'pr': 46},
                    {'head': '87cf780c6353fe48213303b750d439f391ffaf74',
                     'merge': 'ac94014d54337d8b53b0d01dbf88305c3387c24d',
                     'pr': 47},
                    {'head': '55dbf99eaa47a1463e54781076c10914bc89dc6e',
                     'merge': '7ca46decffeffe83d6a6aa44698834e2c03af199',
                     'pr': 49},
                    {'head': 'faf4b05283f72624aa06a45db6cdb8458c792d71',
                     'merge': '11bf5bbf4a9b7be2973acc61bf73ea5d4be38c32',
                     'pr': 45},
                    {'head': '5b3b43973728df89d145ee4f62c7a7d7a526da25',
                     'merge': 'c9dec47bbd262191edc44634f867242be04a9b3a',
                     'pr': 50},
                    {'head': 'cef4190c5807656e118bcee268a5e5bb1072d0d1',
                     'merge': '94cae890b4ea98d11393a15be191c7443ffb4e20',
                     'pr': 52},
                    {'head': '636bc05a6ba305616421780a5cf3a11a87c8488d',
                     'merge': '2b9f00d80bf2ee1e22aee1a69c07d52bb247e94e',
                     'pr': 53}],
 'frontend_ci_head': '2b9f00d80bf2ee1e22aee1a69c07d52bb247e94e',
 'frontend_ci_run': 53289918684,
 'frontend_tree': '648ee3a13dd07aff6a1268038786ccff1509792b'}
CHUNK_SIZE = 512 * 1024
COPY_SIZE = 128 * 1024


def digest(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for chunk in iter(lambda: f.read(COPY_SIZE), b''): h.update(chunk)
    return h.hexdigest()


def safe_rel(raw, prefixes):
    p = PurePosixPath(raw)
    assert raw == p.as_posix() and not p.is_absolute() and p.parts
    assert p.parts[0] in prefixes and all(x not in ('.','..') and PART.fullmatch(x) for x in p.parts)
    return p


def regular(root, rel):
    p = root
    for part in rel.parts:
        p = p / part
        assert not p.is_symlink()
    assert p.is_file()
    return p


def files(root):
    assert root.is_dir() and not root.is_symlink()
    out = {}
    for p in root.rglob('*'):
        assert not p.is_symlink()
        if p.is_file(): out[p.relative_to(root).as_posix()] = p
        else: assert p.is_dir()
    return out


class Entries(HTMLParser):
    def __init__(self):
        super().__init__()
        self.assets = set()
    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        link = values.get('src') if tag == 'script' else values.get('href') if tag == 'link' else None
        if not link: return
        assert isinstance(link,str)
        url = urlsplit(link)
        if url.scheme or url.netloc: return
        if url.path.startswith('/'):
            rel = PurePosixPath(url.path[1:])
            if rel.parts and rel.parts[0] in ASSET_PREFIXES:
                assert not url.query and not url.fragment
                self.assets.add(safe_rel(rel.as_posix(),ASSET_PREFIXES).as_posix())


def entry_assets(dist):
    parser=Entries()
    parser.feed((dist/'index.html').read_text(encoding='utf-8'))
    assert any(p.startswith('js/app.') and p.endswith('.js') for p in parser.assets)
    for p in parser.assets: regular(dist, PurePosixPath(p))
    return sorted(parser.assets)


def load_manifest(payload):
    m=json.loads((payload/'manifest.json').read_text())
    assert m['schema']=='logos-l10-v1'
    assert m['base_backend']==BASE_BACKEND and m['base_frontend']==BASE_FRONTEND
    pins=json.loads((payload/'pins.json').read_text())
    assert pins==PINNED_RELEASE
    assert {k:m[k] for k in pins}==pins
    for k in ('backend','backend_tree','frontend','frontend_tree','frontend_ci_head'):
        assert isinstance(m[k],str) and SHA.fullmatch(m[k])
    assert m['frontend_ci_head']==m['frontend'] and type(m['frontend_ci_run']) is int
    assert m['release']=='l10-'+m['backend'][:8]+'-'+m['frontend'][:8]
    assert set(pins['contract_hashes'])=={'checks.sh','schema-delta.jsonl','migration-files.txt','new-tables.txt'}
    for name,expected_hash in pins['contract_hashes'].items():
        assert SHA256.fullmatch(expected_hash) and digest(regular(payload,Path(name)))==expected_hash
    expected=set()
    assert isinstance(m['files'],dict) and len(m['files'])>2
    for raw,row in m['files'].items():
        rel=safe_rel(raw,{'dist-public','dist-editor'})
        assert len(rel.parts)>1 and type(row['size']) is int and row['size']>=0
        assert SHA256.fullmatch(row['sha256'])
        if row['source']=='previous':
            assert set(row)=={'source','size','sha256'}
        else:
            assert row['source']=='gzip-chunks' and isinstance(row['chunks'],list) and row['chunks']
            assert set(row)=={'source','size','sha256','chunks'}
            for chunk in row['chunks']:
                assert set(chunk)=={'path','size','sha256'}
                p=safe_rel(chunk['path'],{'payload'})
                assert len(p.parts)==2 and type(chunk['size']) is int and 0<chunk['size']<=CHUNK_SIZE
                assert SHA256.fullmatch(chunk['sha256']);expected.add(p.as_posix())
    assert {'dist-public/index.html','dist-editor/index.html'} <= set(m['files'])
    observed={'payload/'+name for name in files(payload/'payload')}
    assert expected==observed
    for mode in ('public','editor'):
        assert m['entries'][mode] and len(set(m['entries'][mode]))==len(m['entries'][mode])
        for raw in m['entries'][mode]:
            safe_rel(raw,ASSET_PREFIXES)
            assert 'dist-'+mode+'/'+raw in m['files']
    return m


def write_manifest(args):
    """Cloud only, after both final approved exact heads and builds exist."""
    payload=Path(args.payload).resolve()
    assert not payload.exists()
    payload.mkdir();(payload/'payload').mkdir()
    old=Path(args.old).resolve()
    (payload/'pins.json').write_text(json.dumps(PINNED_RELEASE,sort_keys=True,indent=2)+'\n')
    for name,expected_hash in PINNED_RELEASE['contract_hashes'].items():
        src=regular(Path(args.contract),Path(name));assert digest(src)==expected_hash;shutil.copyfile(src,payload/name)
    m={'schema':'logos-l10-v1','base_backend':BASE_BACKEND,'base_frontend':BASE_FRONTEND,
       'release':'l10-'+PINNED_RELEASE['backend'][:8]+'-'+PINNED_RELEASE['frontend'][:8],
       **PINNED_RELEASE,
       'files':{},'entries':{}}
    for mode,dist in (('public',Path(args.public)),('editor',Path(args.editor))):
        assert dist.is_dir()
        m['entries'][mode]=entry_assets(dist)
        for raw,p in files(dist).items():
            rel=safe_rel('dist-'+mode+'/'+raw,{'dist-public','dist-editor'})
            size=p.stat().st_size;sha=digest(p);previous=old/rel
            row={'size':size,'sha256':sha}
            if previous.is_file() and not previous.is_symlink() and previous.stat().st_size==size and digest(previous)==sha:
                row['source']='previous'
            else:
                chunks=[]
                with tempfile.TemporaryFile() as tmp:
                    with gzip.GzipFile(fileobj=tmp,mode='wb',mtime=0) as writer,p.open('rb') as source:
                        shutil.copyfileobj(source,writer,COPY_SIZE)
                    tmp.seek(0)
                    for i,data in enumerate(iter(lambda:tmp.read(CHUNK_SIZE),b'')):
                        h=hashlib.sha256(data).hexdigest()
                        name=f'payload/{h}.part'
                        q=payload/name
                        if q.exists():assert digest(q)==h
                        else:q.write_bytes(data)
                        chunks.append({'path':name,'size':len(data),'sha256':h})
                row.update(source='gzip-chunks',chunks=chunks)
            m['files'][rel.as_posix()]=row
    (payload/'manifest.json').write_text(json.dumps(m,ensure_ascii=False,indent=2,sort_keys=True)+'\n')
    load_manifest(payload)
    print('MANIFEST_OK',len(m['files']))


def stage_assets(payload, old, old_backend, target, old_assets, assets):
    m=load_manifest(payload)
    for raw,row in m['files'].items():
        rel=safe_rel(raw,{'dist-public','dist-editor'})
        dst=target/rel;dst.parent.mkdir(parents=True,exist_ok=True)
        assert not dst.exists()
        if row['source']=='previous':
            src=regular(old,rel)
            assert src.stat().st_size==row['size'] and digest(src)==row['sha256']
            shutil.copyfile(src,dst)
        else:
            with tempfile.TemporaryFile(dir=target) as tmp:
                for chunk in row['chunks']:
                    src=regular(payload,safe_rel(chunk['path'],{'payload'}))
                    assert src.stat().st_size==chunk['size'] and digest(src)==chunk['sha256']
                    with src.open('rb') as f:shutil.copyfileobj(f,tmp,COPY_SIZE)
                tmp.seek(0)
                total=0
                with gzip.GzipFile(fileobj=tmp,mode='rb') as f,dst.open('xb') as out:
                    for part in iter(lambda:f.read(COPY_SIZE),b''):
                        total+=len(part);assert total<=row['size'];out.write(part)
        assert dst.stat().st_size==row['size'] and digest(dst)==row['sha256']
        dst.chmod(0o644)
    for mode in ('public','editor'):
        assert entry_assets(target/('dist-'+mode))==m['entries'][mode]
    for source in (old_assets,target/'dist-public',target/'dist-editor'):
        for raw,p in files(source).items():
            rel=PurePosixPath(raw)
            if rel.parts[0] not in ASSET_PREFIXES:continue
            q=assets/rel;q.parent.mkdir(parents=True,exist_ok=True)
            if q.exists(): assert q.is_file() and not q.is_symlink() and digest(q)==digest(p)
            else:shutil.copyfile(p,q);q.chmod(0o644)
    old_m={n:digest(p) for n,p in files(old_backend/'backend/alembic').items() if '__pycache__' not in PurePosixPath(n).parts}
    new_m={n:digest(p) for n,p in files(target/'backend/alembic').items() if '__pycache__' not in PurePosixPath(n).parts}
    assert set(new_m)-set(old_m)==set((payload/'migration-files.txt').read_text().splitlines())
    assert all(new_m.get(k)==v for k,v in old_m.items())
    assert digest(old_backend/'backend/requirements.txt')==digest(target/'backend/requirements.txt')


def transform_dropin(value,old,old_backend,target,mode,port):
    lines=value.strip().splitlines();assert lines.count('[Service]')==1
    assert lines.count('ExecStart=')==1 and lines.count(f'WorkingDirectory={old_backend}/backend')==1
    run=[x for x in lines if x.startswith('ExecStart=') and x!='ExecStart='];assert len(run)==1
    tokens=shlex.split(run[0][len('ExecStart='):]);assert tokens[0]=='/usr/bin/env'
    assert all(re.fullmatch(r'[A-Za-z0-9_./:=@,+-]+',t) for t in tokens)
    env_tokens=[t for t in tokens[1:] if '=' in t];assert len({x.split('=',1)[0] for x in env_tokens})==len(env_tokens)
    vars=dict(t.split('=',1) for t in env_tokens)
    assert vars['LOGOS_FRONTEND_DIST']==f'{old}/dist-{mode}'
    assert vars['LOGOS_FRONTEND_EDITOR']==('0' if mode=='public' else '1')
    assert vars['LOGOS_EDITOR_DYNAMIC_PATH']==('0' if mode=='public' else '1') and vars['STATICS_DIRNAME']=='static'
    uvicorn=[t for t in tokens if t.endswith('/bin/uvicorn')];assert len(uvicorn)==1
    assert tokens[tokens.index('--host')+1]=='127.0.0.1' and tokens[tokens.index('--port')+1]==str(port)
    old_token=f'LOGOS_FRONTEND_DIST={old}/dist-{mode}'
    assert run[0].count(old_token)==1 and value.count(run[0])==1
    new_run=run[0].replace(old_token,f'LOGOS_FRONTEND_DIST={target}/dist-{mode}',1)
    result=value.replace(f'WorkingDirectory={old_backend}/backend',f'WorkingDirectory={target}/backend',1).replace(run[0],new_run,1)
    # Exact inverse proves no path/environment/argument or unrelated line changed.
    assert result.replace(f'WorkingDirectory={target}/backend',f'WorkingDirectory={old_backend}/backend',1).replace(new_run,run[0],1)==value
    return result,uvicorn[0]


def service_env(pid):
    out={}
    for item in Path(f'/proc/{pid}/environ').read_bytes().split(b'\0'):
        if b'=' in item:
            key,val=item.split(b'=',1);key=key.decode()
            if key in ENV_KEYS:out[key]=val.decode()
    return out


def origin_is(value,domain):
    u=urlsplit(value);return u.scheme=='https' and u.hostname==domain and (u.port or 443)==443 and not (u.username or u.password or u.path not in ('','/') or u.query or u.fragment)


def validate_service_pair(args, pub, edt, root, domain):
    for env,mode in ((pub,'public'),(edt,'editor')):
        assert env.get('LOGOS_EXTERNAL_EDITOR_API','0')=='0'
        assert env['LOGOS_FRONTEND_DIST']==f'{root}/dist-{mode}'
        assert env['LOGOS_FRONTEND_EDITOR']==('0' if mode=='public' else '1')
        assert env['LOGOS_EDITOR_DYNAMIC_PATH']==('0' if mode=='public' else '1')
        assert env['STATICS_DIRNAME']=='static' and env['DB_HOST'] in ('localhost','127.0.0.1')
        assert env['DB_PORT']==str(args.pg_port) and env['DB_NAME']==args.db and env['DB_USER']==args.role and env['DB_PASSWORD']
    for k in ('DB_PORT','DB_NAME','DB_USER','DB_PASSWORD'):assert pub[k]==edt[k]
    assert origin_is(edt['LOGOS_EDITOR_ORIGIN'],domain)


def write_private(backup,name,data):
    p=backup/name;assert not p.exists();p.write_text(data);p.chmod(0o600)


def capture_live(args):
    """Lightweight live-process metadata only; no release or asset staging."""
    old,old_backend,target,backup=map(Path,(args.old,args.old_backend,args.target,args.backup))
    assert backup.is_dir() and not backup.is_symlink() and not (backup.stat().st_mode & 0o077)
    assert not target.exists()
    pub,edt=service_env(args.public_pid),service_env(args.editor_pid)
    validate_service_pair(args,pub,edt,old,args.domain)
    p,pv=transform_dropin(Path(args.public_dropin).read_text(),old,old_backend,target,'public',args.public_port)
    e,ev=transform_dropin(Path(args.editor_dropin).read_text(),old,old_backend,target,'editor',args.editor_port)
    assert pv==ev
    uvicorn=Path(ev);assert uvicorn.is_file()
    venv=uvicorn.parent.parent.resolve(strict=True);py=venv/'bin/python';assert py.is_file()
    static=(old_backend/'backend/static').resolve(strict=True);assert static.is_dir()
    assert (old_backend/'backend/.venv').resolve(strict=True)==venv
    for name,value in [('public.next',p),('editor.next',e),('static',str(static)),('python',str(py)),('service-env.json',json.dumps(edt)),('public-ai-flag',pub.get('LOGOS_EXTERNAL_EDITOR_API','absent'))]:
        write_private(backup,name,value)


def stage_live(args):
    """After both services stop, fresh backup verifies and staging RAM gate passes."""
    old,old_backend,target,assets,old_assets,payload,backup=map(Path,(args.old,args.old_backend,args.target,args.assets,args.old_assets,args.payload,args.backup))
    assert backup.is_dir() and not backup.is_symlink() and not (backup.stat().st_mode & 0o077)
    for name in ('public.next','editor.next','static','python','service-env.json','public-ai-flag','database.dump','static.tar','SHA256SUMS','live.before'):
        q=backup/name;assert q.is_file() and not q.is_symlink() and not (q.stat().st_mode & 0o077)
    assert (backup/'database.dump').stat().st_size>0 and (backup/'static.tar').stat().st_size>0
    static=Path((backup/'static').read_text()).resolve(strict=True)
    python=Path((backup/'python').read_text())
    venv=python.parent.parent.resolve(strict=True)
    assert static.is_dir() and python.is_file()
    assert (old_backend/'backend/static').resolve(strict=True)==static
    assert (old_backend/'backend/.venv').resolve(strict=True)==venv
    stage_assets(payload,old,old_backend,target,old_assets,assets)
    (target/'backend/static').symlink_to(static);(target/'backend/.venv').symlink_to(venv)


def app_cli(args):
    b=Path(args.backup);assert os.geteuid()==0 and b.stat().st_uid==0 and not (b.stat().st_mode & 0o077)
    env=json.loads((b/'service-env.json').read_text());python=(b/'python').read_text()
    assert env['DB_NAME']=='logos_public' and env['DB_HOST'] in ('127.0.0.1','localhost')
    assert env['LOGOS_EDITOR_DYNAMIC_PATH']=='1'
    assert env.get('LOGOS_EXTERNAL_EDITOR_API','0')=='0'
    if args.action=='migrate':
        assert args.db=='logos_public' or SCRATCH.fullmatch(args.db)
    else:assert args.db=='logos_public'
    env['DB_NAME']=args.db;env['LOGOS_FRONTEND_DIST']=str(Path(args.target)/'dist-editor')
    env['PATH']='/usr/sbin:/usr/bin:/sbin:/bin';env['LANG']='C.UTF-8';env['PYTHONDONTWRITEBYTECODE']='1'
    env['PGOPTIONS']='-c lock_timeout=15000 -c statement_timeout=300000 -c work_mem=2MB -c maintenance_work_mem=32MB -c max_parallel_workers_per_gather=0'
    if args.action=='check-disabled':
        # The exact staged settings import must stay OFF for both service
        # flag presence cases, including inherited dotenv discovery. Never
        # set the flag in production or issue a grant.
        command=['-c','from settings import config; assert config.EXTERNAL_EDITOR_API_ENABLED is False']
        for mode,flag in (('editor',env.get('LOGOS_EXTERNAL_EDITOR_API','absent')),('public',(b/'public-ai-flag').read_text())):
            assert flag in ('0','absent')
            probe=dict(env)
            if flag=='absent':probe.pop('LOGOS_EXTERNAL_EDITOR_API',None)
            else:probe['LOGOS_EXTERNAL_EDITOR_API']=flag
            probe['LOGOS_FRONTEND_DIST']=str(Path(args.target)/('dist-'+mode))
            probe['LOGOS_FRONTEND_EDITOR']='1' if mode=='editor' else '0'
            probe['LOGOS_EDITOR_DYNAMIC_PATH']='1' if mode=='editor' else '0'
            subprocess.run(['runuser','-u',args.user,'--',python,*command],cwd=Path(args.target)/'backend',env=probe,check=True)
    else:
        command={'check':['-m','pip','check'],'migrate':['-m','alembic','upgrade',NEW_REVISION]}[args.action]
        subprocess.run(['runuser','-u',args.user,'--',python,*command],cwd=Path(args.target)/'backend',env=env,check=True)


def runtime_proof(args):
    """Streaming package/runtime measurement. No environment or credentials read."""
    b,root,repo,pg=map(Path,(args.backup,args.target,args.repo,args.postgres_bin))
    assert os.geteuid()==0 and b.stat().st_uid==0 and not b.is_symlink() and not (b.stat().st_mode & 0o077)
    assert SHA.fullmatch(args.head)
    py=Path((b/'python').read_text())
    venv=py.parent.parent.resolve(strict=True)
    assert (root/'backend/.venv').resolve(strict=True)==venv
    # An external site-packages installation cannot be certified by the venv
    # fingerprint. Preserve the observed configuration rather than claiming
    # that it is sufficient for a future reuse decision.
    cfg=(venv/'pyvenv.cfg').read_text()
    isolated=bool(re.search(r'^include-system-site-packages\s*=\s*false\s*$',cfg,re.I|re.M))
    data=hashlib.sha256();meta=hashlib.sha256()
    def feed(h,v):
        h.update(json.dumps(v,ensure_ascii=True,separators=(',',':')).encode()+b'\n')
    def item(label,p,follow_file=False):
        before=p.lstat()
        target=os.readlink(p) if p.is_symlink() else None
        m=[label,before.st_mode,before.st_uid,before.st_gid,before.st_size,before.st_mtime_ns,before.st_ctime_ns,target]
        if target is not None and follow_file and p.is_file():
            q=p.resolve(strict=True);st=q.stat()
            m.extend([str(q),st.st_mode,st.st_size,st.st_mtime_ns,st.st_ctime_ns])
        feed(meta,m)
        if not args.metadata_only:
            fhash=digest(p) if ((target is None or follow_file) and p.is_file()) else None
            feed(data,[label,before.st_mode,target,fhash])
        after=p.lstat()
        assert (after.st_mtime_ns,after.st_ctime_ns,after.st_size)==(before.st_mtime_ns,before.st_ctime_ns,before.st_size)
    # Exact tracked backend source; never walk live static or read application env.
    entries=subprocess.check_output(['git','-C',str(repo),'ls-tree','-r','-z',args.head]).split(b'\0')
    source_count=0
    for raw in entries:
        if not raw:continue
        info,name=raw.split(b'\t',1);mode,kind,sha=info.decode().split()
        assert kind=='blob' and mode in ('100644','100755')
        rel=Path(name.decode());p=root/'backend'/rel
        assert p.is_file() and not p.is_symlink()
        if not args.metadata_only:
            # Git blob check uses the known archive bytes only; tracked files
            # are small and never contain runtime/operator data.
            size=p.stat().st_size;h=hashlib.sha1(f'blob {size}\0'.encode())
            with p.open('rb') as f:
                for chunk in iter(lambda:f.read(COPY_SIZE),b''):h.update(chunk)
            assert h.hexdigest()==sha
        item('source/'+rel.as_posix(),p);source_count+=1
    assert source_count>0
    # Hash regular venv files including package metadata and Python symlink
    # targets. No walking linked external directories or arbitrary user files.
    external_dirs=[];external_files=[];dependency_count=0
    item('venv-root',venv)
    def walk_error(error):raise error
    for folder,dirs,files in os.walk(venv,followlinks=False,onerror=walk_error):
        dirs.sort();files.sort()
        for name in dirs+files:
            p=Path(folder)/name
            follow_file=False
            if p.is_symlink():
                resolved=p.resolve(strict=True)
                follow_file=resolved.is_relative_to(venv) or resolved==py.resolve(strict=True)
                if resolved.is_dir() and not resolved.is_relative_to(venv):
                    external_dirs.append(p.relative_to(venv).as_posix())
                elif resolved.is_file() and not follow_file:
                    external_files.append(p.relative_to(venv).as_posix())
            item('venv/'+p.relative_to(venv).as_posix(),p,follow_file=follow_file);dependency_count+=1
    assert dependency_count>0
    item('python-executable',py.resolve(strict=True))
    for name in ('postgres','pg_dump','pg_restore','psql','createdb','dropdb'):
        item('postgres-bin/'+name,(pg/name).resolve(strict=True))
    # A future reuse must additionally establish any external interpreter
    # libraries/system packages. Do not equate this evidence with full OS ABI.
    result={'schema':'logos-l10-runtime-proof-v1','source_head':args.head,
            'source_files':source_count,'dependency_entries':dependency_count,
            'isolated_venv':isolated,'external_directory_links':external_dirs,'external_file_links':external_files,
            'metadata_sha256':meta.hexdigest(),
            'content_sha256':None if args.metadata_only else data.hexdigest(),
            'scope':'tracked backend, venv files and links, resolved interpreter, PostgreSQL binaries; not full external OS ABI'}
    print(json.dumps(result,sort_keys=True))


def verify_runtime_proof(args):
    b=Path(args.backup)
    assert os.geteuid()==0 and b.stat().st_uid==0 and not b.is_symlink() and not (b.stat().st_mode & 0o077)
    before=json.loads((b/'runtime.before').read_text())
    after=json.loads((b/'runtime.after').read_text())
    assert SHA256.fullmatch(before['content_sha256']) and after['content_sha256'] is None
    assert SHA256.fullmatch(before['metadata_sha256'])
    assert {k:v for k,v in before.items() if k!='content_sha256'}=={k:v for k,v in after.items() if k!='content_sha256'}


def check_space(paths):
    """Sum per device, so colocated release/assets/backup/PG are never overcommitted."""
    needed={};available={}
    for raw,size in paths:
        p=Path(raw).resolve(strict=True);dev=p.stat().st_dev
        needed[dev]=needed.get(dev,0)+int(size)
        stat=os.statvfs(p);available[dev]=stat.f_bavail*stat.f_frsize
    assert all(available[dev]>=size for dev,size in needed.items())


def manifest_info(args):
    m=load_manifest(Path(args.payload))
    # No editor path, secrets, or shell evaluations.
    for key in ('backend','backend_tree','frontend','frontend_tree','frontend_ci_head','frontend_ci_run','release'):
        print(m[key])
    print(sum(x['size'] for x in m['files'].values()))


def main():
    ap=argparse.ArgumentParser();sub=ap.add_subparsers(dest='operation',required=True)
    pack=sub.add_parser('manifest')
    for key in ('payload','old','public','editor','contract'):pack.add_argument('--'+key,required=True)
    info=sub.add_parser('info');info.add_argument('--payload',required=True)
    capture=sub.add_parser('capture')
    for key in ('old','old-backend','target','backup','db','role','domain','public-dropin','editor-dropin'):capture.add_argument('--'+key,required=True)
    for key in ('public-pid','editor-pid','pg-port','public-port','editor-port'):capture.add_argument('--'+key,type=int,required=True)
    stage=sub.add_parser('stage')
    for key in ('old','old-backend','target','assets','old-assets','payload','backup'):stage.add_argument('--'+key,required=True)
    cli=sub.add_parser('cli')
    for key in ('backup','target','user','db'):cli.add_argument('--'+key,required=True)
    cli.add_argument('action',choices=['check','check-disabled','migrate'])
    proof=sub.add_parser('runtime-proof')
    for key in ('backup','target','repo','head','postgres-bin'):proof.add_argument('--'+key,required=True)
    proof.add_argument('--metadata-only',action='store_true')
    proof_verify=sub.add_parser('verify-runtime-proof');proof_verify.add_argument('--backup',required=True)
    space=sub.add_parser('space');space.add_argument('--require',nargs=2,action='append',required=True)
    args=ap.parse_args()
    try:
        if args.operation=='manifest':write_manifest(args)
        elif args.operation=='info':manifest_info(args)
        elif args.operation=='capture':capture_live(args)
        elif args.operation=='stage':stage_live(args)
        elif args.operation=='cli':app_cli(args)
        elif args.operation=='runtime-proof':runtime_proof(args)
        elif args.operation=='verify-runtime-proof':verify_runtime_proof(args)
        else:check_space(args.require)
    except Exception:
        # Never echo runtime environment, private path or a failed command.
        raise SystemExit('LOGOS_L10_VALIDATION_FAILED') from None


if __name__=='__main__':
    if not __debug__:raise SystemExit('LOGOS_L10_VALIDATION_REQUIRES_ASSERTIONS')
    main()
