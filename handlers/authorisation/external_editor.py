"""Private grant management and narrow HTTPS server-to-server draft API."""
from collections import defaultdict
import json
from threading import Lock
from time import monotonic
from urllib.parse import urlsplit
from uuid import UUID
from anyio import CapacityLimiter, WouldBlock
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from database import Database
from components.auth.editor_sessions import EditorAccessDenied, resolve_editor
from components.auth.editor_permissions import EditorPermissionDenied
from components.auth.external_grants import (
    ExternalDenied, ExternalLimited, ExternalGrantConflict, digest_token, authorize, list_grants, issue_grant, revoke_grant,
)
from components.editorial_external_drafts import (
    site_info, categories, get_draft, new_draft, update_draft, ExternalDraftUnsupported,
)
from components.editorial_drafts import DraftNotFound, DraftConflict, DraftCreationConflict

PREFIX = '/api/integrations/logos/v1'
_HEADERS = {'Cache-Control':'no-store, private','Pragma':'no-cache','X-Robots-Tag':'noindex, nofollow',
            'Referrer-Policy':'no-referrer','X-Content-Type-Options':'nosniff'}
MAX_BODY = 768*1024


class _Budget:
    """Fixed window, bounded memory; all attempts count, not just successful writes."""
    def __init__(self):
        self.lock=Lock(); self.until=0.; self.total=0; self.keys=defaultdict(int)

    def take(self,key):
        with self.lock:
            now=monotonic()
            if now>=self.until:
                self.until=now+60; self.total=0; self.keys.clear()
            if self.total>=120 or self.keys.get(key,0)>=30 or (key not in self.keys and len(self.keys)>=120):
                return max(1,int(self.until-now+1))
            self.total+=1;self.keys[key]+=1
            return None


def _response(value,status=200,**headers):
    return JSONResponse(value,status_code=status,headers={**_HEADERS,**headers})


def _failure(error):
    if isinstance(error,(ExternalDenied,EditorAccessDenied)):
        return _response({'code':'authorization_required','detail':'Подключение недействительно'},401,**{'WWW-Authenticate':'Bearer realm="Logos"'})
    if isinstance(error,EditorPermissionDenied):
        return _response({'code':'scope_denied','detail':'Недостаточно разрешений подключения'},403)
    if isinstance(error,ExternalGrantConflict):
        return _response({'code':'grant_conflict','detail':'Параметры попытки выдачи не совпадают'},409)
    if isinstance(error,ExternalLimited):
        return _response({'code':'grant_limit','detail':'Достигнут предел подключения'},429)
    if isinstance(error,DraftConflict):
        return _response({'code':'draft_conflict','detail':'Черновик уже изменён. Прочитайте текущую версию.','current_version':error.current_version},409)
    if isinstance(error,DraftCreationConflict):
        return _response({'code':'draft_conflict','detail':'Не удалось подтвердить точную попытку сохранения'},409)
    if isinstance(error,ExternalDraftUnsupported):
        return _response({'code':'draft_unsupported','detail':'Этот этап поддерживает только закрытый текстовый черновик без медиа'},409)
    if isinstance(error,LookupError):
        return _response({'code':'not_found','detail':'Запись не найдена'},404)
    if isinstance(error,ValueError):
        return _response({'code':'invalid_request','detail':'Проверьте поля и допустимую разметку'},422)
    if isinstance(error,SQLAlchemyError):
        return _response({'code':'unavailable','detail':'Подключение временно недоступно'},503)
    raise error


async def strict_json(request,limit):
    from handlers.authorisation.editor_session import _read_body
    if request.headers.getlist('content-type')!=['application/json']:
        return None,_response({'code':'invalid_request','detail':'Требуется application/json'},415)
    raw,error=await _read_body(request,limit)
    if error is not None:return None,error
    def unique(pairs):
        value={}
        for key,item in pairs:
            if key in value:raise ValueError
            value[key]=item
        return value
    def nonfinite(_value):raise ValueError
    try:
        return json.loads(raw,object_pairs_hook=unique,parse_constant=nonfinite),None
    except (ValueError,RecursionError):
        return None,_response({'code':'invalid_request','detail':'Не удалось прочитать однозначный JSON'},422)


def _manager(db_token,expected_actor,operation,*args):
    with Database.connect_database(editor=True) as db,db.begin():
        if resolve_editor(db,db_token)!=expected_actor:
            raise ExternalDenied
        return operation(db,db_token,*args)


def attach_management_routes(router, allowed, cookie):
    """Called only by the existing same-origin editor router when enabled."""
    async def manage(request, operation, identity=None):
        if not allowed(request,same_origin_read=request.method=='GET'):
            return _response({'code':'origin_denied','detail':'Доступно только в редакции'},403)
        token=request.cookies.get(cookie)
        if not token:
            return _failure(ExternalDenied())
        supplied=request.headers.getlist('x-logos-grant-actor')
        try:
            actor=UUID(supplied[0]) if len(supplied)==1 else None
            if actor is None or str(actor)!=supplied[0]:raise ValueError
        except (ValueError,TypeError):return _response({'code':'actor_required','detail':'Подтвердите текущую учётную запись'},422)
        args=[]
        if request.method!='GET':
            payload,error=await strict_json(request,2048)
            if error is not None:
                return error
            if identity is not None:
                try:
                    value=UUID(identity)
                    if str(value)!=identity:raise ValueError
                except (ValueError,TypeError):return _failure(LookupError())
                args.append(value)
            args.append(payload)
        try:
            value=await run_in_threadpool(_manager,token,actor,operation,*args)
        except (ExternalDenied,EditorAccessDenied,EditorPermissionDenied,ExternalLimited,ValueError,LookupError,SQLAlchemyError) as error:
            return _failure(error)
        if operation is issue_grant:
            result,created=value
            return _response(result,201 if created else 200)
        return _response(value)

    @router.get('/integrations/sites-grants')
    async def read_grants(request:Request):
        return await manage(request,list_grants)

    @router.post('/integrations/sites-grants')
    async def create_grant(request:Request):
        return await manage(request,issue_grant)

    @router.post('/integrations/sites-grants/{identity}/revoke')
    async def revoke(request:Request,identity:str):
        return await manage(request,revoke_grant,identity)


def _authenticate(digest,action):
    with Database.connect_database(editor=True) as db,db.begin():
        authorize(db,digest,action)


def _operation(digest,action,operation,args):
    with Database.connect_database(editor=True) as db,db.begin():
        principal=authorize(db,digest,action)
        return operation(db,principal,*args)


def build_external_router(origin):
    router=APIRouter(prefix=PREFIX,include_in_schema=False)
    netloc=urlsplit(origin).netloc
    budget=_Budget();slots=CapacityLimiter(2)

    async def execute(request,action,operation,*args,body=False):
        # Server-to-server bearer only. No cookie, no browser Origin, no query
        # token, no alternate host, no arbitrary editor path or CORS transport.
        if request.url.scheme!='https' or request.url.netloc!=netloc or request.headers.getlist('origin') or request.headers.getlist('cookie') or request.url.query:
            return _response({'code':'transport_denied','detail':'Требуется защищённый серверный запрос'},403)
        values=request.headers.getlist('authorization')
        raw=values[0][7:] if len(values)==1 and values[0].startswith('Bearer ') else None
        try:
            digest=digest_token(raw)
        except ExternalDenied:
            delay=budget.take('invalid')
            if delay:return _response({'code':'rate_limit','detail':'Повторите позже'},429,**{'Retry-After':str(delay)})
            return _failure(ExternalDenied())
        delay=budget.take(digest)
        if delay:return _response({'code':'rate_limit','detail':'Повторите позже'},429,**{'Retry-After':str(delay)})
        try:slots.acquire_nowait()
        except WouldBlock:return _response({'code':'busy','detail':'Повторите позже'},429,**{'Retry-After':'2'})
        try:
            if body:
                # Reject invalid/expired/scope mismatch before buffering a body.
                await run_in_threadpool(_authenticate,digest,action)
                payload,error=await strict_json(request,MAX_BODY)
                if error is not None:return error
                args=(*args,payload)
            result=await run_in_threadpool(_operation,digest,action,operation,args)
        except (ExternalDenied,EditorAccessDenied,EditorPermissionDenied,ExternalLimited,DraftConflict,DraftCreationConflict,ExternalDraftUnsupported,LookupError,ValueError,SQLAlchemyError) as error:
            return _failure(error)
        finally:slots.release()
        if operation is new_draft:
            value,created=result
            return _response(value,201 if created else 200)
        return _response(result)

    @router.get('/site-info')
    async def info(request:Request):return await execute(request,'read',site_info)

    @router.get('/categories')
    async def list_categories(request:Request):return await execute(request,'read',categories)

    @router.get('/drafts/{identity}')
    async def read(request:Request,identity:str):return await execute(request,'read',get_draft,identity)

    @router.post('/drafts')
    async def create(request:Request):return await execute(request,'create',new_draft,body=True)

    @router.put('/drafts/{identity}')
    async def update(request:Request,identity:str):return await execute(request,'write',update_draft,identity,body=True)

    return router
