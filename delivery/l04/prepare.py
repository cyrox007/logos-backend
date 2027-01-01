#!/usr/bin/env python3
"""Offline exact release staging and scoped transformations. Never prints private route."""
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


def digest(data): return hashlib.sha256(data).hexdigest()


def stage_assets(payload, old, target, old_assets, assets):
    report=json.loads((payload/'manifest.json').read_text())
    assert report['backend']=='bad25e9ac6d42a940a16c2d2bbdc5c6805cc34a7'
    assert report['frontend']=='8fd6d259bf9bdf0647c206923ff9a08685936344'
    expected_payload=set()
    for name,row in report['files'].items():
        item=PurePosixPath(name)
        assert not item.is_absolute() and '..' not in item.parts and item.parts[0] in ('dist-public','dist-editor')
        if row['source']=='previous':
            previous=old/name; assert previous.is_file() and not previous.is_symlink()
            data=previous.read_bytes()
        else:
            source=PurePosixPath(row['payload']); assert not source.is_absolute() and '..' not in source.parts and source.parts[0]=='payload'
            expected_payload.add(source.as_posix()); compressed=(payload/source).read_bytes()
            assert digest(compressed)==row['payload_sha256']
            if row['source']=='gzip': data=gzip.decompress(compressed)
            else: assert row['source']=='file';data=compressed
        assert len(data)==row['size'] and digest(data)==row['sha256']
        p=target/name; p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(data);p.chmod(0o644)
    observed={p.relative_to(payload).as_posix() for p in (payload/'payload').rglob('*') if p.is_file()}
    assert observed==expected_payload
    for source in (old_assets,target/'dist-public',target/'dist-editor'):
        for p in source.rglob('*'):
            if not p.is_file():continue
            rel=p.relative_to(source)
            if rel.parts[0] not in ('js','css','img','fonts','favicon.ico'):continue
            assert not p.is_symlink();q=assets/rel;q.parent.mkdir(parents=True,exist_ok=True)
            if q.exists():assert q.read_bytes()==p.read_bytes()
            else:shutil.copyfile(p,q);q.chmod(0o644)
    old_m={p.relative_to(old/'backend/alembic').as_posix():digest(p.read_bytes()) for p in (old/'backend/alembic').rglob('*') if p.is_file() and '__pycache__' not in p.parts}
    new_m={p.relative_to(target/'backend/alembic').as_posix():digest(p.read_bytes()) for p in (target/'backend/alembic').rglob('*') if p.is_file() and '__pycache__' not in p.parts}
    assert set(new_m)-set(old_m)=={'versions/logos_0020_editor_entry.py'} and all(new_m.get(k)==v for k,v in old_m.items())
    assert (old/'backend/requirements.txt').read_bytes()==(target/'backend/requirements.txt').read_bytes()


def transform_dropin(value,old,target,mode,port,dynamic):
    lines=value.strip().splitlines(); assert lines.count('[Service]')==1
    assert lines.count('ExecStart=')==1 and lines.count(f'WorkingDirectory={old}/backend')==1
    run=[x for x in lines if x.startswith('ExecStart=') and x!='ExecStart='];assert len(run)==1
    tokens=shlex.split(run[0][len('ExecStart='):]); assert tokens[0]=='/usr/bin/env'
    # Preserve the exact existing venv and every argument; reject unidentified syntax.
    assert all(re.fullmatch(r'[A-Za-z0-9_./:=@,+-]+',t) for t in tokens)
    vars={t.split('=',1)[0]:t.split('=',1)[1] for t in tokens[1:] if '=' in t}
    assert vars['LOGOS_FRONTEND_DIST']==f'{old}/dist-{mode}'
    assert vars['LOGOS_FRONTEND_EDITOR']==('0' if mode=='public' else '1')
    assert vars['STATICS_DIRNAME']=='static'
    assert vars.get('LOGOS_EDITOR_DYNAMIC_PATH','0')=='0'
    venv=[t for t in tokens if t.endswith('/bin/uvicorn')];assert len(venv)==1
    assert tokens[tokens.index('--host')+1]=='127.0.0.1' and tokens[tokens.index('--port')+1]==str(port)
    tokens=[f'LOGOS_FRONTEND_DIST={target}/dist-{mode}' if t.startswith('LOGOS_FRONTEND_DIST=') else t for t in tokens if not t.startswith('LOGOS_EDITOR_DYNAMIC_PATH=')]
    tokens.insert(1,'LOGOS_EDITOR_DYNAMIC_PATH='+('1' if dynamic else '0'))
    result=value.replace(f'WorkingDirectory={old}/backend',f'WorkingDirectory={target}/backend',1).replace(run[0],'ExecStart='+' '.join(tokens),1)
    return result,venv[0]


def blocks(value):
    # Recognize existing scoped location blocks; count braces outside quoted strings/comments.
    found=[]
    for m in re.finditer(r'(?m)^\s*location\s+([^\n{]+?)\s*\{',value):
        start=m.start();body_start=m.end();depth=1;quote=None;escaped=False;comment=False
        for i in range(body_start,len(value)):
            c=value[i]
            if comment:
                if c=='\n':comment=False
                continue
            if escaped:escaped=False;continue
            if c=='\\':escaped=True;continue
            if quote:
                if c==quote:quote=None
                continue
            if c in ('"',"'"):quote=c;continue
            if c=='#':comment=True;continue
            if c=='{':depth+=1
            if c=='}':
                depth-=1
                if depth==0:
                    found.append((m.group(1).strip(),start,i+1,value[body_start:i]));break
        assert depth==0
    return found


def transform_nginx(old,entry,public_port,editor_port,routing):
    assert re.fullmatch(r'/[a-z0-9][a-z0-9-]{2,63}',entry)
    assert '@logos_editor_candidate' not in old
    expected={f'= {entry}',f'^~ {entry}/'}
    legacy={'= /editor','^~ /editor/'}-expected
    current=[];removed=[]
    for header,start,end,body in blocks(old):
        if header in expected:
            assert f'proxy_pass http://127.0.0.1:{editor_port};' in body
            assert 'proxy_set_header Host ' in body and 'error_page' not in body and 'proxy_intercept_errors' not in body
            current.append(body);removed.append((start,end));expected.remove(header)
        elif header in legacy:
            assert re.search(r'\breturn\s+404\s*;',body) and 'proxy_pass' not in body
            removed.append((start,end));legacy.remove(header)
    assert not expected and not legacy and len(current)==2
    normalize=lambda s:re.sub(r'\s+',' ',s).strip()
    assert normalize(current[0])==normalize(current[1])
    # Preserve exact editor HTML proxy settings/limits; use the documented public-first bounded gate.
    public=routing.split('location @logos_editor_candidate {',1)[0]
    assert public.count('proxy_pass http://logos_public_backend;')==1
    public=public.replace('proxy_pass http://logos_public_backend;',f'proxy_pass http://127.0.0.1:{public_port};')
    editor='location @logos_editor_candidate {'+current[0]+'\n    proxy_intercept_errors off;\n}\n'
    for start,end in sorted(removed,reverse=True):old=old[:start]+old[end:]
    assert not any(h in {f'= {entry}',f'^~ {entry}/','= /editor','^~ /editor/'} for h,_,_,_ in blocks(old))
    return old.rstrip()+'\n\n'+public+editor


ENV_KEYS=('DB_HOST','DB_PORT','DB_NAME','DB_USER','DB_PASSWORD','SERVER_HTTP_PROTOCOL','SERVER_ADDR','SERVER_PORT','FRONTEND_HTTP_PROTOCOL','FRONTEND_ADDR','FRONTEND_PORT','STATICS_DIRNAME','LOGOS_EDITOR_ORIGIN','LOGOS_EDITOR_PATH','LOGOS_EDITOR_DYNAMIC_PATH','LOGOS_FRONTEND_DIST','LOGOS_FRONTEND_EDITOR')


def service_env(pid):
    out={}
    for item in Path(f'/proc/{pid}/environ').read_bytes().split(b'\0'):
        if b'=' in item:
            key,val=item.split(b'=',1);key=key.decode()
            if key in ENV_KEYS:out[key]=val.decode()
    return out


def live_prepare(args):
    old,target,assets,old_assets,payload,backup=map(Path,(args.old,args.target,args.assets,args.old_assets,args.payload,args.backup))
    stage_assets(payload,old,target,old_assets,assets)
    pub,edt=service_env(args.public_pid),service_env(args.editor_pid)
    for env,mode in ((pub,'public'),(edt,'editor')):
        assert env['LOGOS_FRONTEND_DIST']==f'{old}/dist-{mode}'
        assert env['LOGOS_FRONTEND_EDITOR']==('0' if mode=='public' else '1')
        assert env['STATICS_DIRNAME']=='static' and env.get('LOGOS_EDITOR_DYNAMIC_PATH','0')=='0'
        assert env['DB_HOST'] in ('localhost','127.0.0.1') and env['DB_PORT']==str(args.pg_port)
        assert env['DB_NAME']==args.db and env['DB_USER']==args.role and env['DB_PASSWORD']
    assert all(pub[k]==edt[k] or (k=='DB_HOST' and {pub[k],edt[k]}<={'localhost','127.0.0.1'}) for k in ('DB_HOST','DB_PORT','DB_NAME','DB_USER','DB_PASSWORD'))
    entry=edt.get('LOGOS_EDITOR_PATH','/editor');assert re.fullmatch(r'/[a-z0-9][a-z0-9-]{2,63}',entry)
    p=Path(args.public_dropin).read_text();e=Path(args.editor_dropin).read_text()
    new_p,pv=transform_dropin(p,old,target,'public',args.public_port,False)
    new_e,ev=transform_dropin(e,old,target,'editor',args.editor_port,False)
    dynamic,_=transform_dropin(e,old,target,'editor',args.editor_port,True)
    assert pv==ev
    uvicorn=Path(ev);assert uvicorn.is_file();venv=uvicorn.parent.parent.resolve();py=venv/'bin/python';assert py.is_file()
    static=(old/'backend/static').resolve(strict=True);assert static.is_dir()
    (target/'backend/static').symlink_to(static);(target/'backend/.venv').symlink_to(venv)
    nginx=Path(args.editor_nginx);public_nginx=Path(args.public_nginx).read_text()
    assert public_nginx.count(str(nginx))==1
    next_nginx=transform_nginx(nginx.read_text(),entry,args.public_port,args.editor_port,(target/'backend/docs/nginx-editor-entry.conf').read_text())
    for name,data in [('public.next',new_p),('editor.static.next',new_e),('editor.dynamic.next',dynamic),('nginx.next',next_nginx),('entry',entry),('python',str(py)),('service-env.json',json.dumps(edt))]:
        (backup/name).write_text(data);(backup/name).chmod(0o600)


def app_cli(args):
    b=Path(args.backup);env=json.loads((b/'service-env.json').read_text());python=(b/'python').read_text();entry=(b/'entry').read_text()
    env['LOGOS_EDITOR_PATH']=entry;env['LOGOS_EDITOR_DYNAMIC_PATH']='0';env['LOGOS_FRONTEND_DIST']=str(Path(args.target)/'dist-editor')
    env['PATH']='/usr/sbin:/usr/bin:/sbin:/bin';env['LANG']='C.UTF-8';env['PYTHONDONTWRITEBYTECODE']='1'
    command={'check':['-m','pip','check'],'migrate':['-m','alembic','upgrade','logos_0020_editor_entry'],'seed':['-m','tools.editor_entry_recovery','initialize'],'seed_check':['-c',"from database import Database; from components.editor_entry_settings import current_entry; from settings import config; import os\nwith Database.connect_database(editor=True) as db:\n assert current_entry(db,static_url=config.STATICS_URLPATH)=={'enabled':True,'path':os.environ['LOGOS_EDITOR_PATH'],'version':1}"]}[args.action]
    subprocess.run(['runuser','-u',args.user,'--',python,*command],cwd=Path(args.target)/'backend',env=env,check=True)


def main():
    ap=argparse.ArgumentParser();sub=ap.add_subparsers(dest='operation',required=True)
    live=sub.add_parser('live')
    for key in ('old','target','assets','old-assets','payload','backup','db','role','public-dropin','editor-dropin','editor-nginx','public-nginx'):live.add_argument('--'+key,required=True)
    for key in ('public-pid','editor-pid','pg-port','public-port','editor-port'):live.add_argument('--'+key,type=int,required=True)
    cli=sub.add_parser('cli');cli.add_argument('--backup',required=True);cli.add_argument('--target',required=True);cli.add_argument('--user',required=True);cli.add_argument('action',choices=['check','migrate','seed','seed_check'])
    args=ap.parse_args()
    try:
        if args.operation=='live':live_prepare(args)
        else:app_cli(args)
    except Exception:
        # Never echo the route, environment or a subprocess command containing private details.
        raise SystemExit('LOGOS_L04_VALIDATION_FAILED') from None


if __name__=='__main__':main()
