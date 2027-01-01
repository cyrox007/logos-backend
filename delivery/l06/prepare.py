#!/usr/bin/env python3
"""L06 frontend-only pinned staging helper. No DB credentials or migration commands."""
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

BASE_BACKEND = '41821bc09a93c39387004df5ec50fce8c53909ea'
BASE_FRONTEND = '072acbe8955eb6e5f47a0e3f1fb39307e965ab9d'
SHA = re.compile(r'[0-9a-f]{40}')
SHA256 = re.compile(r'[0-9a-f]{64}')
PART = re.compile(r'[A-Za-z0-9._-]+')
ASSET_PREFIXES = {'js','css','img','fonts','favicon.ico'}
ENV_KEYS = ('DB_HOST','DB_PORT','DB_NAME','STATICS_DIRNAME','LOGOS_EDITOR_ORIGIN',
            'LOGOS_EDITOR_DYNAMIC_PATH','LOGOS_FRONTEND_DIST','LOGOS_FRONTEND_EDITOR')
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
    assert m['schema']=='logos-l06-v1'
    assert m['base_backend']==BASE_BACKEND and m['base_frontend']==BASE_FRONTEND
    for k in ('backend','backend_tree','backend_ci_head','frontend','frontend_tree','frontend_ci_head'):
        assert isinstance(m[k],str) and SHA.fullmatch(m[k])
    for k in ('backend_ci_run','frontend_ci_run'):
        assert type(m[k]) is int and m[k]>0
    assert m['backend']==BASE_BACKEND and m['frontend']!=BASE_FRONTEND
    assert m['release']=='l06-'+m['backend'][:8]+'-'+m['frontend'][:8]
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
        prev=m['previous_entries'][mode];assert isinstance(prev,dict) and prev
        for raw,sha in prev.items():
            safe_rel(raw,ASSET_PREFIXES);assert SHA256.fullmatch(sha)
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
    m={'schema':'logos-l06-v1','base_backend':BASE_BACKEND,'base_frontend':BASE_FRONTEND,
       'release':'l06-'+args.backend[:8]+'-'+args.frontend[:8],
       'backend':args.backend,'backend_tree':args.backend_tree,
       'backend_ci_head':args.backend_ci_head,'backend_ci_run':args.backend_ci_run,
       'frontend':args.frontend,'frontend_tree':args.frontend_tree,
       'frontend_ci_head':args.frontend_ci_head,'frontend_ci_run':args.frontend_ci_run,
       'files':{},'entries':{},'previous_entries':{}}
    for mode,dist in (('public',Path(args.public)),('editor',Path(args.editor))):
        assert dist.is_dir()
        m['entries'][mode]=entry_assets(dist)
        old_dist=old/('dist-'+mode)
        m['previous_entries'][mode]={raw:digest(regular(old_dist,PurePosixPath(raw))) for raw in entry_assets(old_dist)}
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


def stage_assets(payload, old, target, old_assets, assets):
    m=load_manifest(payload)
    for mode in ('public','editor'):
        old_dist=old/('dist-'+mode);prev=m['previous_entries'][mode]
        assert set(entry_assets(old_dist))==set(prev)
        assert all(digest(regular(old_dist,PurePosixPath(raw)))==sha for raw,sha in prev.items())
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


def transform_dropin(value,old,target,mode,port):
    lines=value.strip().splitlines();assert lines.count('[Service]')==1
    assert lines.count('ExecStart=')==1 and lines.count(f'WorkingDirectory={old}/backend')==1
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
    result=value.replace(run[0],new_run,1)
    # Exact inverse proves the only replacement is the dist token; existing backend working directory stays.
    assert result.replace(new_run,run[0],1)==value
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
        assert env['LOGOS_FRONTEND_DIST']==f'{root}/dist-{mode}'
        assert env['LOGOS_FRONTEND_EDITOR']==('0' if mode=='public' else '1')
        assert env['LOGOS_EDITOR_DYNAMIC_PATH']==('0' if mode=='public' else '1')
        assert env['STATICS_DIRNAME']=='static' and env['DB_HOST'] in ('localhost','127.0.0.1')
        assert env['DB_PORT']==str(args.pg_port) and env['DB_NAME']==args.db
    for k in ('DB_PORT','DB_NAME'):assert pub[k]==edt[k]
    assert origin_is(edt['LOGOS_EDITOR_ORIGIN'],domain)


def write_private(backup,name,data):
    p=backup/name;assert not p.exists();p.write_text(data);p.chmod(0o600)


def live_prepare(args):
    old,target,assets,old_assets,payload,backup=map(Path,(args.old,args.target,args.assets,args.old_assets,args.payload,args.backup))
    stage_assets(payload,old,target,old_assets,assets)
    pub,edt=service_env(args.public_pid),service_env(args.editor_pid)
    validate_service_pair(args,pub,edt,old,args.domain)
    p,pv=transform_dropin(Path(args.public_dropin).read_text(),old,target,'public',args.public_port)
    e,ev=transform_dropin(Path(args.editor_dropin).read_text(),old,target,'editor',args.editor_port)
    assert pv==ev
    uvicorn=Path(ev);assert uvicorn.is_file()
    venv=uvicorn.parent.parent.resolve(strict=True)
    assert (old/'backend/.venv').resolve(strict=True)==venv
    assert (old/'backend/static').resolve(strict=True).is_dir()
    for name,value in [('public.next',p),('editor.next',e)]:write_private(backup,name,value)


def verify_backend(args):
    root=Path(args.backend).resolve(strict=True)
    raw=subprocess.check_output(['git','-C',args.git,'ls-tree','-rz',args.head])
    count=0
    for entry in raw.split(b'\0'):
        if not entry:continue
        meta,name=entry.split(b'\t',1);mode,kind,sha=meta.decode('ascii').split()
        assert mode in ('100644','100755') and kind=='blob' and SHA.fullmatch(sha)
        rel=PurePosixPath(name.decode('utf-8'));assert not rel.is_absolute() and '..' not in rel.parts
        f=regular(root,rel);h=hashlib.sha1();h.update(f'blob {f.stat().st_size}\0'.encode())
        with f.open('rb') as stream:
            for block in iter(lambda:stream.read(COPY_SIZE),b''):h.update(block)
        assert h.hexdigest()==sha;count+=1
    assert count>20
    print('BACKEND_TRACKED_BYTES_UNCHANGED',count)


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
    for key in ('backend','backend_tree','backend_ci_head','backend_ci_run','frontend','frontend_tree','frontend_ci_head','frontend_ci_run','release'):
        print(m[key])
    print(sum(x['size'] for x in m['files'].values()))


def main():
    ap=argparse.ArgumentParser();sub=ap.add_subparsers(dest='operation',required=True)
    pack=sub.add_parser('manifest')
    for key in ('payload','old','public','editor','backend','backend-tree','backend-ci-head','frontend','frontend-tree','frontend-ci-head'):pack.add_argument('--'+key,required=True)
    for key in ('backend-ci-run','frontend-ci-run'):pack.add_argument('--'+key,type=int,required=True)
    info=sub.add_parser('info');info.add_argument('--payload',required=True)
    live=sub.add_parser('live')
    for key in ('old','target','assets','old-assets','payload','backup','db','domain','public-dropin','editor-dropin'):live.add_argument('--'+key,required=True)
    for key in ('public-pid','editor-pid','pg-port','public-port','editor-port'):live.add_argument('--'+key,type=int,required=True)
    verify=sub.add_parser('backend')
    for key in ('backend','git','head'):verify.add_argument('--'+key,required=True)
    space=sub.add_parser('space');space.add_argument('--require',nargs=2,action='append',required=True)
    args=ap.parse_args()
    try:
        if args.operation=='manifest':write_manifest(args)
        elif args.operation=='info':manifest_info(args)
        elif args.operation=='live':live_prepare(args)
        elif args.operation=='backend':verify_backend(args)
        else:check_space(args.require)
    except Exception:
        # Never echo runtime environment, private path or a failed command.
        raise SystemExit('LOGOS_L06_VALIDATION_FAILED') from None


if __name__=='__main__':
    if not __debug__:raise SystemExit('LOGOS_L06_VALIDATION_REQUIRES_ASSERTIONS')
    main()
