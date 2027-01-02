"""HTTP-граница редакторской сессии, отдельно от прежней авторизации."""

from base64 import b64encode
import json
import re
from threading import Lock
from time import monotonic
from urllib.parse import urlsplit
from uuid import UUID

import qrcode
from qrcode.image.svg import SvgPathFillImage

from anyio import CapacityLimiter, WouldBlock, fail_after
from fastapi import APIRouter, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from components.auth.editor_permissions import require_editor_permission, EditorPermissionDenied
from components.editor_entry import DEFAULT_EDITOR_ENTRY, validate_editor_entry
from components.editor_entry_settings import current_entry, read_entry, write_entry, EntryUnavailable, EntryConflict
from components.auth import editor_admin
from components import editorial_article_import as article_import
from components import editorial_research as research
from components import editorial_notes as notes
from components import editorial_research_links as research_links
from components import editorial_methodology as methodology
from components import editorial_sources_private as evidence
from components import editorial_research_claims as claims
from components import editorial_private_search as private_search
from components import editorial_note_import as note_import
from components import editorial_research_import as registry_import
from components.editorial_markdown import MarkdownDiagnostic
from components.editorial_drafts import _draft_image_ids
from starlette.requests import ClientDisconnect

from components.auth.editor_sessions import (
    EDITOR_SESSION_LIFETIME,
    EditorAccessDenied,
    QR_LIFETIME,
    approve_qr_login,
    finish_qr_login,
    login_with_editor_password,
    preview_qr_login,
    qr_confirmation_code,
    start_qr_login,
    login_with_editor_access_key,
    resolve_editor,
    revoke_editor_session,
)
from components.editorial_drafts import (
    CategoryLimitReached, CategorySlugTaken, DraftCategoryInvalid, DraftConflict, DraftCreationAbsent, DraftCreationConflict, DraftImageInvalid, DraftNotFound, PrivateDraftImages,
    PublicationSlugTaken, create_draft, create_initial_draft, verify_initial_draft, create_editor_category, list_draft_revisions,
    list_editor_drafts, list_editor_materials, publish_draft, read_draft, read_draft_revision, render_draft_html, save_draft,
    publication_lifecycle, list_published_revisions,
)
from components.editorial_media import (
    MAX_IMAGE_BYTES, MediaLibraryFull, list_editor_media, prepare_editor_image, read_editor_image, store_editor_image,
    update_metadata, media_usage, delete_unused_media, read_private_pdf, MediaInUse, MediaVersionConflict, change_category_cover,
)
from components.editorial_metadata import MAX_METADATA_BYTES, REGISTRIES, RegistryConflict, list_registry, write_registry
from components.editorial_workflow import WorkflowConflict, read_workflow, change_workflow
from database import Database

_COOKIE = "__Secure-logos-editor"
_COOKIE_PATH = "/api/editor"
_QR_PATH = _COOKIE_PATH + "/session/qr"
_QR_COOKIE = "__Secure-logos-qr"
_MAX_BODY = 256
_MAX_DRAFT_BODY = 1600 * 1024
_MAX_CREATE_DRAFT_BODY = 4096
_MAX_INITIAL_DRAFT_BODY = _MAX_DRAFT_BODY + MAX_METADATA_BYTES + _MAX_CREATE_DRAFT_BODY
_INITIAL_DRAFT_REQUIRED = {"uid", "slug", "title", "content"}
_INITIAL_DRAFT_FIELDS = _INITIAL_DRAFT_REQUIRED | {"category_id", "metadata"}
_PRIVATE_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


class _LoginBudget:
    """Ограниченный бюджет процесса. На входном прокси нужна общая квота."""

    def __init__(self, peer_limit=8, total_limit=60):
        self._lock = Lock()
        self._peer_limit=peer_limit
        self._total_limit=total_limit
        self._until = 0.0
        self._total = 0
        self._peers = {}

    def retry_after(self, peer):
        with self._lock:
            now = monotonic()
            if now >= self._until:
                self._until = now + 60
                self._total = 0
                self._peers.clear()
            used = self._peers.get(peer, 0)
            if used >= self._peer_limit or self._total >= self._total_limit:
                return max(1, int(self._until - now + 1))
            self._peers[peer] = used + 1
            self._total += 1
            return None


def _error(status, detail, **headers):
    return JSONResponse({"detail": detail}, status_code=status, headers={**_PRIVATE_HEADERS, **headers})


def _origin_parts(origin):
    try:
        parts = urlsplit(origin)
        if (parts.scheme == "https" and parts.hostname and not parts.username
                and not parts.password and origin == "https://" + parts.netloc):
            _ = parts.port  # Отбрасываем некорректный порт при настройке.
            return parts
    except ValueError:
        pass
    return None


def _login(payload):
    with Database.connect_database(editor=True) as db, db.begin():
        if "access_key" in payload:
            return login_with_editor_access_key(db, payload["access_key"])
        return login_with_editor_password(db, payload["login"], payload["password"])


def _qr_operation(func, *args):
    with Database.connect_database(editor=True) as db, db.begin():
        return func(db, *args)


def _new_qr(origin, old_browser, editor_path=DEFAULT_EDITOR_ENTRY, dynamic_entry=False, static_url=None):
    with Database.connect_database(editor=True) as db, db.begin():
        if dynamic_entry:
            editor_path = current_entry(db, static_url=static_url)['path']
        request_id, secret = start_qr_login(db, old_browser)
    # Фрагмент не попадает в HTTP-запросы. Секрет браузера в QR не передаётся.
    url = f"{origin}{editor_path}#qr={request_id}"
    qr = qrcode.QRCode(box_size=8, border=4, image_factory=SvgPathFillImage)
    qr.add_data(url)
    svg = qr.make_image().to_string()
    return {"id": str(request_id), "code": qr_confirmation_code(request_id),
            "seconds": int(QR_LIFETIME.total_seconds()),
            "image": "data:image/svg+xml;base64," + b64encode(svg).decode("ascii")}, secret


def _editor_cookie(response, token):
    response.set_cookie(_COOKIE, token, max_age=int(EDITOR_SESSION_LIFETIME.total_seconds()),
                        path=_COOKIE_PATH, secure=True, httponly=True, samesite="strict")
    return response


def _logout(token):
    with Database.connect_database(editor=True) as db, db.begin():
        revoke_editor_session(db, token)


async def _read_body(request, limit, *, timeout=3):
    body = bytearray()
    try:
        with fail_after(timeout):
            async for chunk in request.stream():
                if len(chunk) + len(body) > limit:
                    return None, _error(413, "Слишком большой запрос")
                body.extend(chunk)
        return body, None
    except (ClientDisconnect, TimeoutError):
        return None, _error(400, "Не удалось прочитать запрос")


async def _read_json(request, limit, *, legacy_limit=None, strict=False):
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        return None, _error(415, "Ожидается JSON")
    body, error = await _read_body(request, limit)
    if error is not None:
        return None, error
    try:
        if strict:
            def unique_object(pairs):
                result={}
                for name,value in pairs:
                    if name in result:raise ValueError()
                    result[name]=value
                return result
            def invalid_constant(_):raise ValueError()
            payload=json.loads(body.decode('utf-8'),object_pairs_hook=unique_object,parse_constant=invalid_constant)
        else:
            payload = json.loads(body)
    except (ValueError, RecursionError):
        if legacy_limit is not None and len(body) > legacy_limit:
            return None, _error(413, "Слишком большой запрос")
        return None, _error(400, "Не удалось прочитать запрос")
    if legacy_limit is not None and len(body) > legacy_limit and (not isinstance(payload, dict) or "uid" not in payload):
        return None, _error(413, "Слишком большой запрос")
    return payload, None


def _publication_id(value):
    try:
        return UUID(value)
    except ValueError:
        raise DraftNotFound("Черновик не найден") from None


def _draft(token, publication_id, payload=None, *, preview=False):
    with Database.connect_database(editor=True) as db, db.begin():
        uid = _publication_id(publication_id)
        context = require_editor_permission(db, token, "read" if payload is None else "write", uid)
        editor_uid = context.uid
        if payload is None:
            current = read_draft(db, uid)
            return (current, render_draft_html(db, current.content)) if preview else current
        if context.own_only and not _draft_image_ids(payload["content"]) <= _draft_image_ids(read_draft(db, uid).content):
            raise EditorPermissionDenied("Добавление закрытых изображений недоступно автору")
        if "cover_asset_id" in payload:
            require_editor_permission(db, token, "media_write", uid)
        result = save_draft(db, uid, editor_uid=editor_uid, **payload)
        # Операция могла ждать освобождения строки; при отзыве откатываем запись.
        resolve_editor(db, token)
        return result


def _registry(token, kind, before=None, payload=None, identifier=None, expected_actor=None):
    with Database.connect_database(editor=True) as db, db.begin():
        context = require_editor_permission(db, token, "read" if payload is None and kind != "collections" else "category")
        if expected_actor is not None and context.uid != expected_actor:
            raise research.ResearchActorMismatch()
        result = list_registry(db, kind, before) if payload is None else write_registry(db, kind, payload, identifier)
        if expected_actor is not None:
            after=require_editor_permission(db,token,"category")
            if after.uid!=expected_actor:raise research.ResearchActorMismatch()
        resolve_editor(db, token)
        return result


def _publish(token, publication_id, payload):
    with Database.connect_database(editor=True) as db, db.begin():
        require_editor_permission(db, token, "publish", _publication_id(publication_id))
        return publish_draft(db, _publication_id(publication_id),
                             expected_version=payload["expected_version"], editor_token=token,
                             include_images=payload.get("include_images", False), expected_state_version=payload.get("expected_state_version"))


def _lifecycle(token, publication_id, payload):
    with Database.connect_database(editor=True) as db, db.begin():
        uid=_publication_id(publication_id)
        require_editor_permission(db, token, "write" if payload["operation"] == "metadata" else "publish", uid)
        if payload['operation']=='metadata' and isinstance(payload.get('metadata'),dict):
            incoming=payload['metadata'].get('reading_context')
            if isinstance(incoming,dict) and isinstance(incoming.get('attachments'),list):
                current=(read_draft(db,uid).metadata or {}).get('reading_context',{}).get('attachments',[])
                existing={row['asset_id'] for row in current}
                if any(isinstance(row,dict) and isinstance(row.get('asset_id'),str) and row['asset_id'] not in existing for row in incoming['attachments']):
                    require_editor_permission(db,token,'media_write',uid)
        return publication_lifecycle(db, _publication_id(publication_id), editor_token=token, **payload)


def _workflow(token, publication_id, payload=None):
    with Database.connect_database(editor=True) as db, db.begin():
        uid = _publication_id(publication_id)
        return read_workflow(db, uid, token) if payload is None else change_workflow(db, uid, token, **payload)


def _published_history(token, publication_id, before):
    with Database.connect_database(editor=True) as db, db.begin():
        require_editor_permission(db, token, "read", _publication_id(publication_id))
        return list_published_revisions(db, _publication_id(publication_id), before)


def _require_initial_media_permissions(db, token, context, payload):
    content = payload["content"]
    if context.own_only and isinstance(content, str) and _draft_image_ids(content):
        raise EditorPermissionDenied("Добавление закрытых изображений недоступно автору")
    metadata = payload.get("metadata")
    incoming = metadata.get("reading_context") if isinstance(metadata, dict) else None
    if isinstance(incoming, dict) and isinstance(incoming.get("attachments"), list):
        if any(isinstance(row, dict) and isinstance(row.get("asset_id"), str) for row in incoming["attachments"]):
            require_editor_permission(db, token, "media_write")


def _create_draft(token, payload):
    with Database.connect_database(editor=True) as db, db.begin():
        context = require_editor_permission(db, token, "create")
        if "uid" not in payload:
            result = create_draft(db, owner_uid=context.uid, **payload)
            resolve_editor(db, token)
            return result, True
        require_editor_permission(db, token, "write")
        _require_initial_media_permissions(db, token, context, payload)
        result, created = create_initial_draft(db, owner_uid=context.uid, **payload)
        resolve_editor(db, token)
        return result, created


def _initial_status(token, publication_id, payload):
    with Database.connect_database(editor=True) as db, db.begin():
        context = require_editor_permission(db, token, "create")
        require_editor_permission(db, token, "write")
        try:
            result = verify_initial_draft(db, publication_id=publication_id, owner_uid=context.uid, **payload)
        except (DraftCreationAbsent, DraftCreationConflict):
            # Negative verification may also have waited on a row/grant. Do not
            # return an authoritative absence for an expired or changed session.
            if resolve_editor(db, token) != context.uid:
                raise EditorAccessDenied("Нет действующей редакционной сессии")
            raise
        # Only a matching unchanged draft can return content. Re-check the current
        # role without looking up mutable references or creating any rows.
        _require_initial_media_permissions(db, token, context, payload)
        if resolve_editor(db, token) != context.uid:
            raise EditorAccessDenied("Нет действующей редакционной сессии")
        return result


def _initial_draft_value(result):
    return {"publication_id": str(result.publication_id), "version": result.version,
            "title": result.title, "content": result.content, "published_version": result.published_version,
            "state_version": result.state_version, "status": result.status,
            "category_id": str(result.category_id) if result.category_id else None,
            "metadata": result.metadata, "cover_asset_id": None}


def _initial_conflict_response():
    return JSONResponse({"detail": "Не удалось подтвердить создание черновика. Проверьте адрес и состояние сохранения.",
                         "code": "draft_creation_conflict"}, status_code=409, headers=_PRIVATE_HEADERS)


def _create_category(token, payload):
    with Database.connect_database(editor=True) as db, db.begin():
        require_editor_permission(db, token, "category")
        result = create_editor_category(db, **payload)
        resolve_editor(db, token)
        return result


def _manage_category(token, raw_id=None, payload=None, *, remove=False):
    from components.editorial_categories import list_categories, change_category
    with Database.connect_database(editor=True) as db, db.begin():
        require_editor_permission(db, token, "category")
        result = list_categories(db) if raw_id is None else change_category(db, raw_id, payload, remove=remove)
        resolve_editor(db, token)
        return result


def _list_drafts(token, before, status=None, category=None, publication_id=None):
    with Database.connect_database(editor=True) as db, db.begin():
        context = require_editor_permission(db, token, "read", publication_id)
        owner = context.uid if context.own_only else None
        result = (list_editor_drafts(db, before=before, owner_uid=owner) if status is None
                  else list_editor_materials(db, before=before, status=status, category_id=category,
                                             publication_id=publication_id, owner_uid=owner))
        resolve_editor(db, token)
        return result


def _list_media(token, before, query=""):
    with Database.connect_database(editor=True) as db, db.begin():
        require_editor_permission(db, token, "media_read")
        result = list_editor_media(db, before=before, query=query)
        resolve_editor(db, token)
        return result


def _preview_media(token, raw_id):
    with Database.connect_database(editor=True) as db, db.begin():
        require_editor_permission(db, token, "media_read")
        try:
            asset_id = UUID(raw_id)
        except ValueError:
            return None
        if str(asset_id) != raw_id:
            return None
        result = read_editor_image(db, asset_id)
        resolve_editor(db, token)
        return (result.mime_type, bytes(result.private_image)) if result is not None else None


def _require_media_editor(token):
    with Database.connect_database(editor=True) as db, db.begin():
        require_editor_permission(db, token, "media_write")


def _save_media(token, raw, mime, filename):
    image = prepare_editor_image(raw, mime, filename)
    with Database.connect_database(editor=True) as db, db.begin():
        require_editor_permission(db, token, "media_write")
        result = store_editor_image(db, image)
        resolve_editor(db, token)
        return result


def _history(token, publication_id, *, before=None, version=None):
    with Database.connect_database(editor=True) as db, db.begin():
        uid = _publication_id(publication_id)
        require_editor_permission(db, token, "read", uid)

        def parse(value):
            if not (len(value) <= 10 and value.isascii() and value.isdecimal()):
                raise ValueError("Некорректная версия черновика")
            return int(value)

        if version is not None:
            result = read_draft_revision(db, uid, parse(version))
        else:
            result = list_draft_revisions(db, uid, before=parse(before) if before is not None else None)
        resolve_editor(db, token)
        return result


def build_router(origin, editor_path=DEFAULT_EDITOR_ENTRY, *, dynamic_entry=False, static_url=None, external_enabled=False):
    editor_path = validate_editor_entry(editor_path)
    parts = _origin_parts(origin)
    if parts is None:
        return None

    router = APIRouter(prefix=_COOKIE_PATH, include_in_schema=False)
    budget = _LoginBudget()
    qr_budget = _LoginBudget()
    login_slots = CapacityLimiter(2)
    upload_slots = CapacityLimiter(2)
    docx_slots = CapacityLimiter(1)
    docx_budget = _LoginBudget(peer_limit=6,total_limit=12)
    docx_download_budget = _LoginBudget(peer_limit=6,total_limit=12)
    private_search_slots = CapacityLimiter(2)

    def allowed(request, *, same_origin_read=False):
        if request.url.scheme != "https" or request.url.netloc != parts.netloc:
            return False
        supplied = request.headers.getlist("origin")
        return supplied == [origin] or (
            same_origin_read and not supplied
            and request.headers.getlist("sec-fetch-site") == ["same-origin"]
        )

    if external_enabled:
        from handlers.authorisation.external_editor import attach_management_routes
        attach_management_routes(router, allowed, _COOKIE)

    async def login_response(request, fields, limit):
        if not allowed(request):
            return _error(403, "Вход редактора доступен только на сайте Логоса")
        delay = budget.retry_after(request.client.host if request.client else "")
        if delay is not None:
            return _error(429, "Слишком много попыток. Попробуйте позже", **{"Retry-After": str(delay)})
        payload, error = await _read_json(request, limit)
        if error is not None:
            return error
        if not isinstance(payload, dict) or set(payload) != fields:
            return _error(400, "Укажите логин и пароль или ключ редактора")
        try:
            login_slots.acquire_nowait()
        except WouldBlock:
            return _error(429, "Слишком много попыток. Попробуйте позже", **{"Retry-After": "2"})
        try:
            token = await run_in_threadpool(_login, payload)
        except EditorAccessDenied:
            return _error(401, "Неверные данные для входа")
        except SQLAlchemyError:
            return _error(503, "Вход редактора временно недоступен")
        finally:
            login_slots.release()
        return _editor_cookie(Response(status_code=204, headers=_PRIVATE_HEADERS), token)

    @router.post("/session")
    async def open_session(request: Request):
        return await login_response(request, {"access_key"}, _MAX_BODY)

    @router.post("/session/password")
    async def open_password_session(request: Request):
        return await login_response(request, {"login", "password"}, 2048)

    @router.post("/session/qr")
    async def create_qr(request: Request):
        if not allowed(request):
            return _error(403, "Вход доступен только на сайте Логоса")
        delay = qr_budget.retry_after(request.client.host if request.client else "")
        if delay is not None:
            return _error(429, "Слишком много запросов", **{"Retry-After": str(delay)})
        try:
            payload, secret = await run_in_threadpool(_new_qr, origin, request.cookies.get(_QR_COOKIE), editor_path, dynamic_entry, static_url)
        except (SQLAlchemyError,EntryUnavailable):
            return _error(503, "Вход редактора временно недоступен")
        response = JSONResponse(payload, status_code=201, headers=_PRIVATE_HEADERS)
        response.set_cookie(_QR_COOKIE, secret, max_age=int(QR_LIFETIME.total_seconds()),
                            path=_QR_PATH, secure=True, httponly=True, samesite="strict")
        return response

    async def qr_request(request, operation, credential):
        if not allowed(request):
            return _error(403, "Вход доступен только на сайте Логоса"), None
        payload, error = await _read_json(request, _MAX_BODY)
        if error is not None:
            return error, None
        try:
            if not isinstance(payload, dict) or set(payload) != {"id"} or not isinstance(payload["id"], str):
                raise ValueError
            request_id = UUID(payload["id"])
            if str(request_id) != payload["id"]:
                raise ValueError
        except ValueError:
            return _error(400, "Некорректный запрос входа"), None

        try:
            result = await run_in_threadpool(_qr_operation, operation, request_id, request.cookies.get(credential))
        except EditorAccessDenied:
            return _error(401, "Нет действующей сессии или запроса входа"), None
        except SQLAlchemyError:
            return _error(503, "Вход редактора временно недоступен"), None
        return None, result

    @router.post("/session/qr/preview")
    async def preview_qr(request: Request):
        error, code = await qr_request(request, preview_qr_login, _COOKIE)
        if error is not None:
            return error
        if code is None:
            return _error(410, "Запрос входа больше недоступен")
        return JSONResponse({"code": code}, headers=_PRIVATE_HEADERS)

    @router.post("/session/qr/approve")
    async def approve_qr(request: Request):
        error, approved = await qr_request(request, approve_qr_login, _COOKIE)
        if error is not None:
            return error
        return Response(status_code=204, headers=_PRIVATE_HEADERS) if approved else _error(410, "Запрос входа больше недоступен")

    @router.post("/session/qr/finish")
    async def finish_qr(request: Request):
        error, result = await qr_request(request, finish_qr_login, _QR_COOKIE)
        if error is not None:
            return error
        status, token = result
        if status == "pending":
            return Response(status_code=202, headers=_PRIVATE_HEADERS)
        if status == "gone":
            return _error(410, "Запрос входа больше недоступен")
        response = _editor_cookie(Response(status_code=204, headers=_PRIVATE_HEADERS), token)
        response.delete_cookie(_QR_COOKIE, path=_QR_PATH, secure=True, httponly=True, samesite="strict")
        return response

    @router.delete("/session")
    async def close_session(request: Request):
        if not allowed(request):
            return _error(403, "Выход редактора доступен только на сайте Логоса")
        token = request.cookies.get(_COOKIE)
        if token:
            try:
                await run_in_threadpool(_logout, token)
            except EditorAccessDenied:
                pass
            except SQLAlchemyError:
                return _error(503, "Не удалось завершить сессию. Повторите выход.")
        response = Response(status_code=204, headers=_PRIVATE_HEADERS)
        response.delete_cookie(_COOKIE, path=_COOKIE_PATH, secure=True, httponly=True, samesite="strict")
        return response

    async def draft_response(request, publication_id, payload=None, *, publish=False, preview=False):
        try:
            token = request.cookies.get(_COOKIE)
            if publish:
                result = await run_in_threadpool(_publish, token, publication_id, payload)
            elif preview:
                result, html = await run_in_threadpool(_draft, token, publication_id, preview=True)
            else:
                result = await run_in_threadpool(_draft, token, publication_id, payload)
        except EditorPermissionDenied:
            return _error(403, "Недостаточно редакционных полномочий")
        except EditorAccessDenied:
            return _error(401, "Сессия редактора недействительна")
        except DraftNotFound:
            return _error(404, "Черновик не найден")
        except DraftConflict as exc:
            return JSONResponse({"detail": str(exc), "current_version": exc.current_version},
                                status_code=409, headers=_PRIVATE_HEADERS)
        except WorkflowConflict as exc:
            return _error(409, str(exc))
        except (DraftImageInvalid, PrivateDraftImages) as error:
            return _error(422, str(error))
        except ValueError:
            return _error(422, "Проверьте версию, название и текст" if publish
                          else "Проверьте версию, название и размер текста")
        except SQLAlchemyError:
            return _error(503, "Черновики временно недоступны")
        value = {"publication_id": str(result.publication_id), "version": result.version,
                 "published_version": result.published_version, "state_version": result.state_version, "status": result.status, "category_id": str(result.category_id) if result.category_id else None, "metadata": result.metadata}
        if result.cover_asset_id is not None:
            value["cover_asset_id"] = str(result.cover_asset_id)
        if preview:
            value.update(title=result.title, html=html)
            return JSONResponse(value, headers={**_PRIVATE_HEADERS, "X-Robots-Tag": "noindex, nofollow"})
        if not publish:
            value.update(title=result.title, content=result.content)
        return JSONResponse(value, headers=_PRIVATE_HEADERS)

    @router.get("/drafts")
    async def get_drafts(request: Request):
        if not allowed(request, same_origin_read=True):
            return _error(403, "Черновики доступны только на сайте Логоса")
        token = request.cookies.get(_COOKIE)
        if not token:
            return _error(401, "Сессия редактора недействительна")
        query = request.query_params.multi_items()
        if query and (len(query) != 1 or query[0][0] != "before"):
            return _error(422, "Для списка черновиков допустим только один параметр before")
        try:
            result = await run_in_threadpool(_list_drafts, token, query[0][1] if query else None)
        except EditorPermissionDenied:
            return _error(403, "Недостаточно редакционных полномочий")
        except EditorAccessDenied:
            return _error(401, "Сессия редактора недействительна")
        except ValueError:
            return _error(422, "Некорректный курсор списка черновиков")
        except DraftNotFound:
            return _error(404, "Материал не найден")
        except SQLAlchemyError:
            return _error(503, "Черновики временно недоступны")
        return JSONResponse(result, headers=_PRIVATE_HEADERS)

    @router.get("/materials")
    async def get_materials(request: Request):
        if not allowed(request, same_origin_read=True):
            return _error(403, "Материалы доступны только на сайте Логоса")
        token = request.cookies.get(_COOKIE)
        if not token:
            return _error(401, "Сессия редактора недействительна")
        query = request.query_params.multi_items()
        params = dict(query)
        if len(params) != len(query) or params.keys() - {"before", "status", "category_id", "publication_id"}:
            return _error(422, "Неизвестный или повторяющийся параметр списка материалов")
        try:
            publication = params.get("publication_id")
            parsed_publication = None
            if publication is not None:
                parsed_publication = UUID(publication)
                if len(params) != 1 or str(parsed_publication) != publication:
                    raise ValueError("Invalid publication selector")
            category = params.get("category_id")
            if category is not None:
                parsed_category = UUID(category)
                if str(parsed_category) != category:
                    raise ValueError("Invalid category UUID")
            else:
                parsed_category = None
            result = await run_in_threadpool(
                _list_drafts, token, params.get("before"), params.get("status", "all"),
                parsed_category, parsed_publication,
            )
        except EditorPermissionDenied:
            return _error(403, "Недостаточно редакционных полномочий")
        except EditorAccessDenied:
            return _error(401, "Сессия редактора недействительна")
        except ValueError:
            return _error(422, "Проверьте материал, рубрику, статус или курсор списка")
        except DraftNotFound:
            return _error(404, "Материал не найден")
        except SQLAlchemyError:
            return _error(503, "Список материалов временно недоступен")
        return JSONResponse(result, headers=_PRIVATE_HEADERS)

    @router.get("/media")
    async def get_media(request: Request):
        if not allowed(request, same_origin_read=True):
            return _error(403, "Медиатека доступна только на сайте Логоса")
        token = request.cookies.get(_COOKIE)
        if not token:
            return _error(401, "Сессия редактора недействительна")
        query = request.query_params.multi_items()
        params = dict(query)
        if len(params) != len(query) or set(params) - {"before","q"}:
            return _error(422, "Некорректные параметры медиатеки")
        try:
            result = await run_in_threadpool(_list_media, token, params.get("before"), params.get("q",""))
        except EditorPermissionDenied:
            return _error(403, "Недостаточно редакционных полномочий")
        except EditorAccessDenied:
            return _error(401, "Сессия редактора недействительна")
        except ValueError:
            return _error(422, "Некорректный курсор медиатеки")
        except SQLAlchemyError:
            return _error(503, "Медиатека временно недоступна")
        return JSONResponse(result, headers={**_PRIVATE_HEADERS, "X-Robots-Tag": "noindex, nofollow"})

    @router.get("/media/{asset_id}/preview")
    async def preview_media(request: Request, asset_id: str):
        if not allowed(request, same_origin_read=True):
            return _error(403, "Предпросмотр доступен только на сайте Логоса")
        token = request.cookies.get(_COOKIE)
        if not token:
            return _error(401, "Сессия редактора недействительна")
        if request.query_params:
            return _error(422, "Предпросмотр не принимает параметры")
        try:
            result = await run_in_threadpool(_preview_media, token, asset_id)
        except EditorPermissionDenied:
            return _error(403, "Недостаточно редакционных полномочий")
        except EditorAccessDenied:
            return _error(401, "Сессия редактора недействительна")
        except SQLAlchemyError:
            return _error(503, "Медиатека временно недоступна")
        if result is None:
            return _error(404, "Изображение не найдено")
        mime, data = result
        return Response(data, media_type=mime, headers={
            **_PRIVATE_HEADERS, "X-Robots-Tag": "noindex, nofollow",
            "Cross-Origin-Resource-Policy": "same-origin", "Content-Disposition": "inline",
        })

    @router.post("/media")
    async def upload_media(request: Request):
        if not allowed(request):
            return _error(403, "Загрузка доступна только на сайте Логоса")
        token = request.cookies.get(_COOKIE)
        if not token:
            return _error(401, "Сессия редактора недействительна")
        mime = request.headers.get("content-type", "").strip().lower()
        if mime not in {"image/png", "image/jpeg", "image/webp", "application/pdf"} or request.headers.get("content-encoding"):
            return _error(415, "Допустимы PNG, JPEG, WebP и PDF")
        names = request.headers.getlist("x-logos-filename")
        if len(names) != 1 or request.query_params:
            return _error(422, "Передайте имя изображения в X-Logos-Filename")
        try:
            upload_slots.acquire_nowait()
        except WouldBlock:
            return _error(429, "Загрузка занята. Попробуйте позже", **{"Retry-After": "2"})
        try:
            await run_in_threadpool(_require_media_editor, token)
            raw, error = await _read_body(request, MAX_IMAGE_BYTES, timeout=15)
            if error is not None:
                return error
            result = await run_in_threadpool(_save_media, token, raw, mime, names[0])
        except EditorPermissionDenied:
            return _error(403, "Недостаточно редакционных полномочий")
        except EditorAccessDenied:
            return _error(401, "Сессия редактора недействительна")
        except MediaLibraryFull:
            return _error(409, "Закрытая медиатека заполнена")
        except ValueError:
            return _error(422, "Проверьте имя, формат и размеры изображения")
        except SQLAlchemyError:
            return _error(503, "Медиатека временно недоступна")
        finally:
            upload_slots.release()
        return JSONResponse(result, status_code=201,
                            headers={**_PRIVATE_HEADERS, "X-Robots-Tag": "noindex, nofollow"})

    async def site_configuration(request, kind, slug=None):
        from components.site_settings import (read_settings, write_settings, list_info_pages, read_info_page, write_info_page, change_logo, SettingsConflict)
        if not allowed(request, same_origin_read=request.method == "GET"):
            return _error(403, "Настройки доступны только на сайте Логоса")
        token = request.cookies.get(_COOKIE)
        if not token:
            return _error(401, "Сессия редактора недействительна")
        payload = None
        if request.method != "GET":
            payload, error = await _read_json(request, 96 * 1024)
            if error is not None:
                return error
        def perform():
            with Database.connect_database(editor=True) as db, db.begin():
                require_editor_permission(db, token, "users")
                if kind == "logo":
                    require_editor_permission(db, token, "media_write")
                    return change_logo(db,payload)
                if kind == "settings":
                    return read_settings(db) if payload is None else write_settings(db,payload)
                if payload is not None:
                    return {"item":write_info_page(db,payload)}
                return {"item":read_info_page(db,slug,public=False)} if slug else {"items":list_info_pages(db)}
        try:
            result = await run_in_threadpool(perform)
        except EditorPermissionDenied:
            return _error(403, "Недостаточно редакционных полномочий")
        except EditorAccessDenied:
            return _error(401, "Сессия редактора недействительна")
        except SettingsConflict as error:
            return _error(409,str(error))
        except ValueError:
            return _error(422, "Проверьте данные настроек")
        except SQLAlchemyError:
            return _error(503, "Не удалось выполнить операцию")
        return JSONResponse(result,headers=_PRIVATE_HEADERS)

    @router.get("/settings")
    @router.put("/settings")
    async def editor_settings(request: Request):
        return await site_configuration(request,"settings")

    @router.get('/settings/entry')
    @router.put('/settings/entry')
    async def editor_entry_settings(request: Request):
        read = request.method == 'GET'
        if not allowed(request, same_origin_read=read):
            return _error(403, 'Настройки доступны только на сайте Логоса')
        token = request.cookies.get(_COOKIE)
        if not token:
            return _error(401, 'Сессия редактора недействительна')
        if request.query_params:
            return _error(422, 'Некорректные параметры настройки')
        payload = None
        if not read:
            payload,error=await _read_json(request,1024)
            if error is not None:
                return error
        def perform():
            with Database.connect_database(editor=True) as db, db.begin():
                if read:
                    return read_entry(db,token,dynamic=dynamic_entry,configured_path=editor_path,static_url=static_url)
                return write_entry(db,token,payload,dynamic=dynamic_entry,static_url=static_url)
        try:
            result=await run_in_threadpool(perform)
        except EditorPermissionDenied:
            return _error(403,'Недостаточно редакционных полномочий')
        except EditorAccessDenied:
            return _error(401,'Сессия редактора недействительна')
        except EntryConflict as error:
            return _error(409,str(error))
        except ValueError:
            return _error(422,'Проверьте адрес и подтвердите изменение')
        except (SQLAlchemyError,EntryUnavailable):
            return _error(503,'Редакционный адрес временно недоступен')
        return JSONResponse(result,headers=_PRIVATE_HEADERS)

    @router.put("/settings/logo")
    async def editor_logo(request: Request):
        return await site_configuration(request,"logo")

    @router.get("/pages")
    @router.put("/pages")
    async def editor_pages(request: Request):
        return await site_configuration(request,"pages")

    @router.get("/pages/{slug}")
    async def editor_page(request: Request, slug: str):
        return await site_configuration(request,"pages",slug)

    @router.get("/categories")
    async def get_categories(request: Request):
        from components.editorial_categories import CategoryConflict
        if not allowed(request, same_origin_read=True):
            return _error(403, "Рубрики доступны только на сайте Логоса")
        token = request.cookies.get(_COOKIE)
        if not token:
            return _error(401, "Сессия редактора недействительна")
        try:
            result = await run_in_threadpool(_manage_category, token)
        except EditorPermissionDenied:
            return _error(403, "Недостаточно редакционных полномочий")
        except EditorAccessDenied:
            return _error(401, "Сессия редактора недействительна")
        except CategoryConflict as error:
            return _error(409, str(error))
        except SQLAlchemyError:
            return _error(503, "Не удалось загрузить рубрики")
        return JSONResponse({"items": result}, headers=_PRIVATE_HEADERS)

    @router.put("/categories/{raw_id}")
    @router.delete("/categories/{raw_id}")
    async def manage_category(request: Request, raw_id: str):
        from components.editorial_categories import CategoryConflict
        if not allowed(request):
            return _error(403, "Рубрики доступны только на сайте Логоса")
        token = request.cookies.get(_COOKIE)
        if not token:
            return _error(401, "Сессия редактора недействительна")
        payload, error = await _read_json(request, 32 * 1024)
        if error is not None:
            return error
        try:
            result = await run_in_threadpool(_manage_category, token, raw_id, payload, remove=request.method == "DELETE")
        except EditorPermissionDenied:
            return _error(403, "Недостаточно редакционных полномочий")
        except EditorAccessDenied:
            return _error(401, "Сессия редактора недействительна")
        except CategoryConflict as error:
            return _error(409, str(error))
        except ValueError:
            return _error(422, "Проверьте данные рубрики")
        except SQLAlchemyError:
            return _error(503, "Не удалось изменить рубрику")
        return JSONResponse({"item": result}, headers=_PRIVATE_HEADERS)

    async def registry_response(request, kind, identifier=None):
        if kind not in REGISTRIES:
            return _error(404, "Справочник не найден")
        if not allowed(request, same_origin_read=request.method == "GET"):
            return _error(403, "Справочник доступен только на сайте Логоса")
        token = request.cookies.get(_COOKIE)
        if not token:
            return _error(401, "Сессия редактора недействительна")
        query = request.query_params.multi_items()
        payload = None
        if request.method == 'GET':
            if query and (len(query) != 1 or query[0][0] != 'before'):
                return _error(422, "Некорректный курсор")
        else:
            if query:
                return _error(422, "Некорректные параметры")
            payload, error = await _read_json(request, 32 * 1024)
            if error is not None:
                return error
            if not isinstance(payload, dict):
                return _error(422, "Некорректная запись")
        try:
            expected_actor=None
            if kind=="collections":
                actors=request.headers.getlist("x-logos-research-actor")
                if len(actors)>1 or (payload and payload.get("section_schema")==2 and len(actors)!=1):
                    raise ValueError()
                if actors:expected_actor=research._uid(actors[0])
            item = await run_in_threadpool(_registry, token, kind, query[0][1] if query else None, payload, identifier, expected_actor)
        except research.ResearchActorMismatch:
            return JSONResponse({"code":"research_actor_mismatch","detail":"Редакторская сессия изменилась"},status_code=409,headers=_PRIVATE_HEADERS)
        except EditorPermissionDenied:
            return _error(403, "Недостаточно редакционных полномочий")
        except EditorAccessDenied:
            return _error(401, "Сессия редактора недействительна")
        except RegistryConflict as exc:
            return _error(409, str(exc))
        except ValueError:
            return _error(422, "Проверьте поля справочника")
        except SQLAlchemyError:
            return _error(503, "Справочник временно недоступен")
        return JSONResponse(item, status_code=201 if request.method == 'POST' else 200, headers=_PRIVATE_HEADERS)

    @router.get("/registry/{kind}")
    async def get_registry(request: Request, kind: str):
        return await registry_response(request, kind)

    @router.post("/registry/{kind}")
    async def post_registry(request: Request, kind: str):
        return await registry_response(request, kind)

    @router.put("/registry/{kind}/{identifier}")
    async def put_registry(request: Request, kind: str, identifier: str):
        return await registry_response(request, kind, identifier)


    @router.post("/categories")
    async def post_category(request: Request):
        if not allowed(request):
            return _error(403, "Рубрики доступны только на сайте Логоса")
        token = request.cookies.get(_COOKIE)
        if not token:
            return _error(401, "Сессия редактора недействительна")
        payload, error = await _read_json(request, _MAX_CREATE_DRAFT_BODY)
        if error is not None:
            return error
        required = {"slug", "title"}
        if not isinstance(payload, dict) or not (required <= payload.keys() <= required | {"parent_id"}):
            return _error(422, "Укажите название, адрес и при необходимости родительскую рубрику")
        try:
            result = await run_in_threadpool(_create_category, token, payload)
        except EditorPermissionDenied:
            return _error(403, "Недостаточно редакционных полномочий")
        except EditorAccessDenied:
            return _error(401, "Сессия редактора недействительна")
        except CategorySlugTaken:
            return _error(409, "Этот адрес рубрики уже занят")
        except CategoryLimitReached:
            return _error(409, "Достигнут предел числа рубрик")
        except DraftCategoryInvalid:
            return _error(422, "Выберите существующую родительскую рубрику")
        except ValueError:
            return _error(422, "Проверьте название и адрес рубрики")
        except SQLAlchemyError:
            return _error(503, "Не удалось создать рубрику")
        return JSONResponse(result, status_code=201, headers=_PRIVATE_HEADERS)

    def _import_operation(token, expected_actor, operation, *args):
        with Database.connect_database(editor=True) as db, db.begin():
            context = require_editor_permission(db, token, "users")
            if context.role != "admin" or not {"read", "create", "write", "media_write"} <= set(context.permissions):
                raise EditorPermissionDenied
            # Actor is frozen by the initiating editor. A neighboring tab can
            # replace the browser cookie; never bind an old form to the new
            # authenticated administrator, even on a replay/cancel/no-op.
            if context.uid != expected_actor:
                raise article_import.ImportError("import_actor_mismatch")
            result = operation(db, context.uid, *args)
            if resolve_editor(db, token) != context.uid:
                raise EditorAccessDenied("Нет действующей редакционной сессии")
            return result

    def _import_error(code, status=422, reason=None):
        messages = {"import_invalid": "Проверьте HTML, изображения и контрольные суммы",
                    "import_conflict": "Импорт уже завершён, занят или параметры изменились",
                    "import_cancelled": "Этот импорт явно отменён; повторное создание запрещено",
                    "import_actor_required": "Укажите исходного редактора импорта",
                    "import_actor_mismatch": "Редакторская сессия изменилась; импорт не выполнен",
                    "import_incomplete": "Загрузите все изображения перед сохранением черновика",
                    "import_quota": "Закрытая медиатека заполнена",
                    "import_origin_quota": "Лимит хранения исходников исследовательских статей достигнут",
                    "import_docx_unsupported": "Структура DOCX не соответствует поддерживаемой политике. Файл не сохранён",
                    "import_docx_incomplete": "Не загружен проверенный исходный DOCX",
                    "import_docx_busy": "Подготовка DOCX занята. Повторите проверку позже",
                    "import_not_found": "Импорт не найден или срок хранения истёк"}
        headers={**_PRIVATE_HEADERS,**({"Retry-After":"2"} if code=="import_docx_busy" else {})}
        result={"detail":messages[code],"code":code}
        if code=="import_docx_unsupported" and isinstance(reason,str) and re.fullmatch(r"[a-z0-9_]{1,80}",reason):
            result["reason"]=reason
        return JSONResponse(result,status_code=status,headers=headers)

    async def import_response(request, operation, *args, body=None):
        if not allowed(request, same_origin_read=request.method == "GET"):
            return _error(403, "Импорт доступен только на сайте Логоса")
        token = request.cookies.get(_COOKIE)
        if not token:
            return _error(401, "Сессия редактора недействительна")
        if request.query_params or request.headers.get("content-encoding"):
            return _import_error("import_invalid")
        actors = request.headers.getlist("x-logos-import-actor")
        try:
            if len(actors) != 1 or len(actors[0]) != 36:
                raise ValueError
            expected_actor = UUID(actors[0])
            if str(expected_actor) != actors[0]:
                raise ValueError
        except ValueError:
            return _import_error("import_actor_required")
        try:
            if body == "json":
                # Reject unauthorized clients before reading a large body.
                await run_in_threadpool(_import_operation, token, expected_actor, lambda db, owner: None)
                payload, error = await _read_json(request, _MAX_INITIAL_DRAFT_BODY)
                if error is not None:
                    return error
                args = (payload,)
            elif body == "docx" or operation is article_import.docx_original:
                from components.editorial_article_docx import DOCX_MIME,DOCX_MAX_BYTES
                # Exact MIME, actor & ACL and bounded budget before reading or
                # parsing bytes. No broad archive endpoint or larger legacy body.
                if body=="docx" and request.headers.get("content-type","").strip().lower()!=DOCX_MIME:
                    return _error(415,"Ожидается исходный DOCX")
                await run_in_threadpool(_import_operation, token, expected_actor, lambda db, owner: None)
                try:
                    docx_slots.acquire_nowait()
                except WouldBlock:
                    return _import_error("import_docx_busy",429)
                try:
                    budget_for_request=docx_budget if body=="docx" else docx_download_budget
                    delay=budget_for_request.retry_after(str(expected_actor))
                    if delay is not None:
                        return _error(429,"Слишком много запросов DOCX. Повторите позже",**{"Retry-After":str(delay)})
                    if body=="docx":
                        length=request.headers.get("content-length")
                        if length is not None:
                            try:size=int(length)
                            except ValueError:return _import_error("import_invalid")
                            if size<1:return _import_error("import_invalid")
                            if size>DOCX_MAX_BYTES:return _error(413,"Исходный DOCX больше 8 МиБ")
                        raw,error=await _read_body(request,DOCX_MAX_BYTES,timeout=30)
                        if error is not None:return error
                        result=await run_in_threadpool(_import_operation,token,expected_actor,operation,*args,raw)
                        return JSONResponse(result,headers=_PRIVATE_HEADERS)
                    raw,sha,uid=await run_in_threadpool(_import_operation,token,expected_actor,operation,*args)
                    return Response(raw,media_type=DOCX_MIME,headers={**_PRIVATE_HEADERS,
                        "Content-Disposition":f'attachment; filename="original-{uid}.docx"',
                        "X-Logos-Source-Sha256":sha,"X-Robots-Tag":"noindex, nofollow","Cross-Origin-Resource-Policy":"same-origin","Content-Security-Policy":"default-src 'none'; sandbox"})
                finally:
                    docx_slots.release()
            elif body == "image":
                mime = request.headers.get("content-type", "").strip().lower()
                if mime not in {"image/png", "image/jpeg", "image/webp"}:
                    return _error(415, "Допустимы PNG, JPEG и WebP")
                await run_in_threadpool(_import_operation, token, expected_actor, lambda db, owner: None)
                try:
                    upload_slots.acquire_nowait()
                except WouldBlock:
                    return _error(429, "Загрузка занята. Попробуйте позже", **{"Retry-After": "2"})
                try:
                    raw, error = await _read_body(request, MAX_IMAGE_BYTES, timeout=15)
                    if error is not None:
                        return error
                    result = await run_in_threadpool(_import_operation, token, expected_actor, operation, *args, raw, mime)
                finally:
                    upload_slots.release()
                return JSONResponse(result, headers=_PRIVATE_HEADERS)
            result = await run_in_threadpool(_import_operation, token, expected_actor, operation, *args)
        except EditorPermissionDenied:
            return _error(403, "Недостаточно редакционных полномочий")
        except EditorAccessDenied:
            return _error(401, "Сессия редактора недействительна")
        except article_import.ImportError as exc:
            code = exc.code
            return _import_error(code, 404 if code == "import_not_found" else 429 if code=="import_docx_busy" else 422 if code in ("import_invalid","import_docx_unsupported") else 409,reason=exc.reason)
        except (DraftCreationConflict, PublicationSlugTaken):
            return _import_error("import_conflict", 409)
        except MediaLibraryFull:
            return _import_error("import_quota", 409)
        except (DraftCategoryInvalid, DraftImageInvalid, ValueError, RecursionError, TypeError):
            return _import_error("import_invalid")
        except SQLAlchemyError:
            return _error(503, "Импорт временно недоступен")
        if operation is article_import.status and result is None:
            return _import_error("import_not_found", 404)
        if operation is article_import.discard:
            return Response(status_code=204, headers=_PRIVATE_HEADERS)
        if operation is article_import.begin:
            value, created = result
            return JSONResponse(value, status_code=201 if created else 200, headers=_PRIVATE_HEADERS)
        return JSONResponse(result, headers=_PRIVATE_HEADERS)

    @router.post("/article-imports")
    async def begin_article_import(request: Request):
        return await import_response(request, article_import.begin, body="json")

    @router.post("/article-imports/docx-preview")
    async def preview_article_import_docx(request: Request):
        return await import_response(request, article_import.docx_preview, body="docx")

    @router.put("/article-imports/{uid}/docx-original")
    async def upload_article_import_docx(request: Request, uid: str):
        return await import_response(request, article_import.docx_upload, uid, body="docx")

    @router.get("/article-imports/origins/{uid}/docx-original")
    async def download_article_import_docx(request: Request, uid: str):
        return await import_response(request, article_import.docx_original, uid)

    @router.post("/article-imports/origin-preview")
    async def preview_article_import_origin(request: Request):
        return await import_response(request, article_import.origin_preview, body="json")

    @router.get("/article-imports/origins/{uid}/original")
    async def get_article_import_origin_original(request: Request, uid: str):
        return await import_response(request, article_import.origin_original, uid)

    @router.get("/article-imports/current")
    async def current_article_import(request: Request):
        return await import_response(request, article_import.current)

    @router.get("/article-imports/{uid}")
    async def get_article_import(request: Request, uid: str):
        return await import_response(request, article_import.status, uid)

    @router.put("/article-imports/{uid}/images/{key}")
    async def upload_article_import_image(request: Request, uid: str, key: str):
        return await import_response(request, article_import.upload, uid, key, body="image")

    @router.post("/article-imports/{uid}/complete")
    async def complete_article_import(request: Request, uid: str):
        return await import_response(request, article_import.complete, uid)

    @router.post("/article-imports/{uid}/cancel")
    async def cancel_article_import(request: Request, uid: str):
        return await import_response(request, article_import.cancel, uid)

    @router.delete("/article-imports/{uid}")
    async def discard_article_import(request: Request, uid: str):
        return await import_response(request, article_import.discard, uid)

    def _research_operation(token, expected_actor, permission, operation, *args):
        with Database.connect_database(editor=True) as db, db.begin():
            context = require_editor_permission(db, token, "create" if permission in ("note-docx-create","registry-import-create") else permission)
            if permission in ("note-docx-create","registry-import-create") and not {"read","create","write"}<=set(context.permissions):
                raise EditorPermissionDenied()
            if context.uid != expected_actor:
                raise research.ResearchActorMismatch()
            result = operation(db, context.uid, *args)
            if resolve_editor(db, token) != context.uid:
                raise EditorAccessDenied()
            return result

    async def research_response(request, permission, operation, *args, body=False, query=False):
        if not allowed(request, same_origin_read=request.method == "GET"):
            return _error(403, "Исследования доступны только на сайте Логоса")
        token = request.cookies.get(_COOKIE)
        if not token:
            return _error(401, "Сессия редактора недействительна")
        actors = request.headers.getlist("x-logos-research-actor")
        if len(actors) != 1:
            return _error(422, "Укажите исходного редактора")
        try:
            actor = research._uid(actors[0])
            if request.headers.get("content-encoding"):
                raise ValueError()
            params = dict(request.query_params)
            if len(params) != len(request.query_params.multi_items()) or (params and not query):
                raise ValueError()
            if body=="note-docx" or operation is note_import.docx_original:
                from components.editorial_article_docx import DOCX_MIME
                if body=="note-docx" and request.headers.get("content-type","").strip().lower()!=note_import.DOCX_FRAME_MIME:
                    return _error(415,"Ожидается исходный DOCX в ограниченном пакете заметки")
                await run_in_threadpool(_research_operation,token,actor,permission,lambda db,owner:None)
                # Same process slot and budgets as article DOCX. The shared
                # converter also uses one cross-worker PostgreSQL try-lock.
                try:
                    docx_slots.acquire_nowait()
                except WouldBlock:
                    return _import_error("import_docx_busy",429)
                try:
                    if body=="note-docx":
                        length=request.headers.get("content-length")
                        if length is not None:
                            try:size=int(length)
                            except ValueError:return _error(422,"Проверьте размер пакета DOCX")
                            if size<1:return _error(422,"Пустой пакет DOCX")
                            if size>note_import.DOCX_FRAME_LIMIT:return _error(413,"Пакет DOCX превышает допустимый размер")
                    budget_for_request=docx_budget if body=="note-docx" else docx_download_budget
                    delay=budget_for_request.retry_after(str(actor))
                    if delay is not None:
                        return _error(429,"Слишком много запросов DOCX. Повторите позже",**{"Retry-After":str(delay)})
                    if body=="note-docx":
                        raw,error=await _read_body(request,note_import.DOCX_FRAME_LIMIT,timeout=30)
                        if error is not None:return error
                        result=await run_in_threadpool(_research_operation,token,actor,permission,operation,raw)
                        if operation is note_import.docx_commit:
                            value,created=result
                            return JSONResponse(value,status_code=201 if created else 200,headers=_PRIVATE_HEADERS)
                        return JSONResponse(result,headers=_PRIVATE_HEADERS)
                    raw,sha,uid=await run_in_threadpool(_research_operation,token,actor,permission,operation,*args)
                    return Response(raw,media_type=DOCX_MIME,headers={**_PRIVATE_HEADERS,
                        "Content-Disposition":f'attachment; filename="original-{uid}.docx"',
                        "X-Logos-Source-Sha256":sha,"X-Robots-Tag":"noindex, nofollow","Cross-Origin-Resource-Policy":"same-origin",
                        "Content-Security-Policy":"default-src 'none'; sandbox"})
                finally:
                    docx_slots.release()
            if body == "file":
                mime=request.headers.get("content-type","").strip().lower()
                names=request.headers.getlist("x-logos-filename")
                if mime not in {"image/png","image/jpeg","image/webp","application/pdf"} or len(names)!=1:
                    return _error(422, "Проверьте имя и формат вложения")
                await run_in_threadpool(_research_operation,token,actor,permission,lambda db,owner: evidence._parent(db,owner,args[0],args[1],write=True))
                try:
                    upload_slots.acquire_nowait()
                except WouldBlock:
                    return _error(429, "Загрузка занята. Попробуйте позже", **{"Retry-After":"2"})
                try:
                    raw,error=await _read_body(request,MAX_IMAGE_BYTES,timeout=15)
                    if error is not None:return error
                    result=await run_in_threadpool(_research_operation,token,actor,permission,operation,*args,raw,mime,names[0])
                finally:
                    upload_slots.release()
                return JSONResponse(result,headers=_PRIVATE_HEADERS)
            if body:
                await run_in_threadpool(_research_operation, token, actor, permission, lambda db, owner: None)
                payload, error = await _read_json(request, 128 * 1024 if body=="registry-import" else 300 * 1024,strict=body=="registry-import")
                if error is not None:
                    return error
                args = (*args, payload)
            if query:
                args = (*args, params)
            result = await run_in_threadpool(_research_operation, token, actor, permission, operation, *args)
        except EditorPermissionDenied:
            return _error(403, "Недостаточно редакционных полномочий")
        except EditorAccessDenied:
            return _error(401, "Сессия редактора недействительна")
        except research.ResearchNotFound:
            return _error(404, "Исследование не найдено")
        except research.ResearchActorMismatch:
            return JSONResponse({"detail": "Редакторская сессия изменилась", "code": "research_actor_mismatch"}, status_code=409, headers=_PRIVATE_HEADERS)
        except MediaLibraryFull:
            return _error(409, "Лимит приватных вложений исчерпан")
        except research.ResearchConflict:
            return _error(409, "Сессия или версия изменилась. Проверьте текущие данные.")
        except MarkdownDiagnostic as exc:
            return JSONResponse({"detail":"Markdown требует ручной проверки","code":"markdown_unsupported","reason":exc.reason,"line":exc.line}, status_code=422, headers=_PRIVATE_HEADERS)
        except article_import.ImportError as exc:
            return _import_error(exc.code,429 if exc.code=="import_docx_busy" else 422,reason=exc.reason)
        except (ValueError, TypeError, RecursionError):
            return _error(422, "Проверьте параметры исследования")
        except SQLAlchemyError:
            return _error(503, "Исследования временно недоступны")
        if operation is evidence.download:
            from urllib.parse import quote
            name,data=result
            return Response(data,media_type="application/octet-stream",headers={**_PRIVATE_HEADERS,"Content-Disposition":"attachment; filename*=UTF-8''"+quote(name,safe=""),"X-Robots-Tag":"noindex, nofollow","Cross-Origin-Resource-Policy":"same-origin","Content-Security-Policy":"default-src 'none'; sandbox"})
        if operation in (research.create, notes.create, methodology.create_direction, methodology.create_methodology,evidence.create_source,evidence.create_use,claims.create,note_import.commit,registry_import.commit,registry_import.commit_methodology,registry_import.commit_source):
            result, created = result
            return JSONResponse(result, status_code=201 if created else 200, headers=_PRIVATE_HEADERS)
        return JSONResponse(result, headers=_PRIVATE_HEADERS)

    @router.post("/source-imports/preview")
    async def preview_private_source_import(request: Request):
        return await research_response(request,"registry-import-create",registry_import.preview_source,body="registry-import")

    @router.post("/source-imports/commit")
    async def commit_private_source_import(request: Request):
        return await research_response(request,"registry-import-create",registry_import.commit_source,body="registry-import")

    @router.get("/source-imports")
    async def private_source_import_receipts(request: Request):
        return await research_response(request,"read",registry_import.list_source_receipts,query=True)

    @router.get("/source-imports/{uid}")
    async def private_source_import_receipt(request: Request,uid: str):
        return await research_response(request,"read",registry_import.get_source_receipt,uid)

    @router.get("/source-imports/{uid}/original")
    async def private_source_import_original(request: Request,uid: str):
        response=await research_response(request,"read",registry_import.original_source,uid)
        response.headers["X-Robots-Tag"]="noindex, nofollow"
        response.headers["Cross-Origin-Resource-Policy"]="same-origin"
        return response

    @router.post("/methodology-imports/preview")
    async def preview_methodology_import(request: Request):
        return await research_response(request,"registry-import-create",registry_import.preview_methodology,body="registry-import")

    @router.post("/methodology-imports/commit")
    async def commit_methodology_import(request: Request):
        return await research_response(request,"registry-import-create",registry_import.commit_methodology,body="registry-import")

    @router.get("/methodology-imports")
    async def methodology_import_receipts(request: Request):
        return await research_response(request,"read",registry_import.list_methodology_receipts,query=True)

    @router.get("/methodology-imports/{uid}")
    async def methodology_import_receipt(request: Request,uid: str):
        return await research_response(request,"read",registry_import.get_methodology_receipt,uid)

    @router.get("/methodology-imports/{uid}/original")
    async def methodology_import_original(request: Request,uid: str):
        response=await research_response(request,"read",registry_import.original_methodology,uid)
        response.headers["X-Robots-Tag"]="noindex, nofollow"
        response.headers["Cross-Origin-Resource-Policy"]="same-origin"
        return response

    @router.post("/research-imports/preview")
    async def preview_registry_import(request: Request):
        return await research_response(request,"registry-import-create",registry_import.preview,body="registry-import")

    @router.post("/research-imports/commit")
    async def commit_registry_import(request: Request):
        return await research_response(request,"registry-import-create",registry_import.commit,body="registry-import")

    @router.get("/research-imports")
    async def registry_import_receipts(request: Request):
        return await research_response(request,"read",registry_import.list_receipts,query=True)

    @router.get("/research-imports/{uid}")
    async def registry_import_receipt(request: Request,uid: str):
        return await research_response(request,"read",registry_import.get_receipt,uid)

    @router.get("/research-imports/{uid}/original")
    async def registry_import_original(request: Request,uid: str):
        response=await research_response(request,"read",registry_import.original,uid)
        response.headers["X-Robots-Tag"]="noindex, nofollow"
        response.headers["Cross-Origin-Resource-Policy"]="same-origin"
        return response

    @router.post("/note-imports/docx-preview")
    async def preview_note_import_docx(request: Request):
        return await research_response(request,"note-docx-create",note_import.docx_preview,body="note-docx")

    @router.post("/note-imports/docx-commit")
    async def commit_note_import_docx(request: Request):
        return await research_response(request,"note-docx-create",note_import.docx_commit,body="note-docx")

    @router.get("/note-imports/{uid}/docx-original")
    async def download_note_import_docx(request: Request,uid: str):
        return await research_response(request,"read",note_import.docx_original,uid)

    @router.post("/note-imports/preview")
    async def preview_note_import(request: Request):
        return await research_response(request, "create", note_import.preview, body=True)

    @router.post("/note-imports/commit")
    async def commit_note_import(request: Request):
        return await research_response(request, "create", note_import.commit, body=True)

    @router.get("/note-imports")
    async def list_note_import_receipts(request: Request):
        return await research_response(request,"read",note_import.list_receipts,query=True)

    @router.get("/note-imports/{uid}")
    async def note_import_receipt(request: Request, uid: str):
        return await research_response(request, "read", note_import.get_receipt, uid)

    @router.get("/note-imports/{uid}/original")
    async def note_import_original(request: Request, uid: str):
        response=await research_response(request,"read",note_import.original,uid)
        response.headers["X-Robots-Tag"]="noindex, nofollow"
        response.headers["Cross-Origin-Resource-Policy"]="same-origin"
        return response

    @router.post("/research-search")
    async def search_workshop(request: Request):
        # POST keeps confidential terms out of access-log URLs. The existing
        # actor/origin/read checks and bounded JSON body still apply.
        try:
            private_search_slots.acquire_nowait()
        except WouldBlock:
            return _error(429, "Поиск занят. Попробуйте позже", **{"Retry-After": "2"})
        try:
            response=await research_response(request, "read", private_search.search, body=True)
            response.headers["X-Robots-Tag"]="noindex, nofollow"
            response.headers["Cross-Origin-Resource-Policy"]="same-origin"
            return response
        finally:
            private_search_slots.release()

    @router.get("/researches")
    async def list_research(request: Request):
        return await research_response(request, "read", research.list_research, query=True)

    @router.get("/researches/types")
    async def research_types(request: Request):
        def page(db, owner, params):
            if set(params) - {"before"}:
                raise ValueError()
            return list_registry(db, "publication-types", params.get("before"))
        return await research_response(request, "read", page, query=True)

    @router.post("/researches")
    async def create_research(request: Request):
        return await research_response(request, "create", research.create, body=True)

    @router.get("/researches/{uid}")
    async def get_research(request: Request, uid: str):
        return await research_response(request, "read", research.read, uid)

    @router.put("/researches/{uid}")
    async def change_research(request: Request, uid: str):
        return await research_response(request, "write", research.change, uid, body=True)

    @router.get("/researches/{uid}/history")
    async def research_history(request: Request, uid: str):
        def page(db, owner, raw, params):
            if set(params) - {"before"}:
                raise ValueError()
            return research.history(db, owner, raw, params.get("before"))
        return await research_response(request, "read", page, uid, query=True)

    @router.get("/researches/{uid}/history/{version}")
    async def research_revision(request: Request, uid: str, version: str):
        if not version.isascii() or not version.isdecimal() or len(version) > 9 or int(version) < 1:
            return _error(422, "Некорректная версия")
        return await research_response(request, "read", research.revision, uid, int(version))

    @router.get("/researches/{uid}/links")
    async def get_research_links(request: Request, uid: str):
        return await research_response(request, "read", research_links.read, uid)

    @router.get("/researches/{uid}/link-options")
    async def research_link_options(request: Request, uid: str):
        return await research_response(request, "read", research_links.options, uid, query=True)

    @router.put("/researches/{uid}/links")
    async def change_research_links(request: Request, uid: str):
        return await research_response(request, "write", research_links.change, uid, body=True)

    @router.get("/methodology/{kind}")
    async def list_methodology(request: Request, kind: str):
        return await research_response(request, "read", methodology.list_entries, kind, query=True)

    @router.post("/methodology/{kind}")
    async def create_methodology(request: Request, kind: str):
        operation = {"direction": methodology.create_direction, "methodology": methodology.create_methodology}.get(kind)
        if operation is None:
            return _error(422, "Некорректный вид методологии")
        return await research_response(request, "create", operation, body=True)

    @router.get("/methodology/{kind}/{uid}")
    async def read_methodology(request: Request, kind: str, uid: str):
        return await research_response(request, "read", methodology.read, kind, uid)

    @router.put("/methodology/{kind}/{uid}")
    async def change_methodology(request: Request, kind: str, uid: str):
        return await research_response(request, "write", methodology.change, kind, uid, body=True)

    @router.get("/methodology/{kind}/{uid}/history")
    async def methodology_history(request: Request, kind: str, uid: str):
        return await research_response(request, "read", methodology.history, kind, uid, query=True)

    @router.get("/methodology/{kind}/{uid}/history/{version}")
    async def methodology_revision(request: Request, kind: str, uid: str, version: str):
        if not version.isascii() or not version.isdecimal() or len(version) > 9 or int(version) < 1:
            return _error(422, "Некорректная версия")
        return await research_response(request, "read", methodology.revision, kind, uid, int(version))

    @router.get("/researches/{uid}/methodology")
    async def research_methodology(request: Request, uid: str):
        return await research_response(request, "read", methodology.pins, uid)

    @router.put("/researches/{uid}/methodology")
    async def change_research_methodology(request: Request, uid: str):
        return await research_response(request, "write", methodology.change_pins, uid, body=True)

    @router.get("/researches/{uid}/claims")
    async def research_claims(request: Request,uid:str):
        return await research_response(request,"read",claims.list_claims,uid,query=True)

    @router.post("/researches/{uid}/claims")
    async def create_research_claim(request: Request,uid:str):
        return await research_response(request,"write",claims.create,uid,body=True)

    @router.get("/researches/{uid}/claims/{claim_id}")
    async def read_research_claim(request: Request,uid:str,claim_id:str):
        return await research_response(request,"read",claims.read,uid,claim_id)

    @router.put("/researches/{uid}/claims/{claim_id}")
    async def change_research_claim(request: Request,uid:str,claim_id:str):
        return await research_response(request,"write",claims.change,uid,claim_id,body=True)

    @router.get("/researches/{uid}/claims/{claim_id}/history")
    async def research_claim_history(request: Request,uid:str,claim_id:str):
        return await research_response(request,"read",claims.history,uid,claim_id,query=True)

    @router.get("/researches/{uid}/claims/{claim_id}/history/{version}")
    async def research_claim_revision(request: Request,uid:str,claim_id:str,version:str):
        if not version.isascii() or not version.isdecimal() or len(version)>9 or int(version)<1:return _error(422,"Некорректная версия")
        return await research_response(request,"read",claims.revision,uid,claim_id,int(version))

    @router.get("/research-sources")
    async def research_sources(request: Request):
        return await research_response(request,"read",evidence.list_sources,query=True)

    @router.post("/research-sources")
    async def create_research_source(request: Request):
        return await research_response(request,"create",evidence.create_source,body=True)

    @router.get("/research-sources/{uid}")
    async def read_research_source(request: Request,uid:str):
        return await research_response(request,"read",evidence.read_source,uid)

    @router.put("/research-sources/{uid}")
    async def change_research_source(request: Request,uid:str):
        return await research_response(request,"write",evidence.change_source,uid,body=True)

    @router.get("/research-sources/{uid}/history/{version}")
    async def research_source_revision(request: Request,uid:str,version:str):
        if not version.isascii() or not version.isdecimal() or len(version)>9 or int(version)<1:return _error(422,"Некорректная версия")
        return await research_response(request,"read",evidence.source_revision,uid,int(version))

    @router.get("/researches/{uid}/sources")
    async def research_source_uses(request: Request,uid:str):
        return await research_response(request,"read",evidence.list_uses,uid,query=True)

    @router.post("/researches/{uid}/sources")
    async def create_research_source_use(request: Request,uid:str):
        return await research_response(request,"write",evidence.create_use,uid,body=True)

    @router.put("/researches/{uid}/sources/{use_id}")
    async def change_research_source_use(request: Request,uid:str,use_id:str):
        return await research_response(request,"write",evidence.change_use,uid,use_id,body=True)

    @router.get("/researches/{uid}/sources/{use_id}/history/{version}")
    async def research_source_use_revision(request: Request,uid:str,use_id:str,version:str):
        if not version.isascii() or not version.isdecimal() or len(version)>9 or int(version)<1:return _error(422,"Некорректная версия")
        return await research_response(request,"read",evidence.use_revision,uid,use_id,int(version))

    @router.get("/research-media/{kind}/{uid}")
    async def research_media(request: Request,kind:str,uid:str):
        return await research_response(request,"read",evidence.list_attachments,kind,uid)

    @router.put("/research-media/{kind}/{uid}/{asset_id}")
    async def upload_research_media(request: Request,kind:str,uid:str,asset_id:str):
        return await research_response(request,"write",evidence.upload,kind,uid,asset_id,body="file")

    @router.get("/research-media/{kind}/{uid}/{asset_id}")
    async def download_research_media(request: Request,kind:str,uid:str,asset_id:str):
        return await research_response(request,"read",evidence.download,kind,uid,asset_id)

    @router.get("/notes")
    async def list_notes(request: Request):
        return await research_response(request, "read", notes.list_notes, query=True)

    @router.post("/notes")
    async def create_note(request: Request):
        return await research_response(request, "create", notes.create, body=True)

    @router.get("/notes/{uid}")
    async def read_note(request: Request, uid: str):
        return await research_response(request, "read", notes.read, uid)

    @router.put("/notes/{uid}")
    async def change_note(request: Request, uid: str):
        return await research_response(request, "write", notes.change, uid, body=True)

    @router.get("/notes/{uid}/history")
    async def note_history(request: Request, uid: str):
        return await research_response(request, "read", notes.history, uid, query=True)

    @router.get("/notes/{uid}/history/{version}")
    async def note_revision(request: Request, uid: str, version: str):
        if not version.isascii() or not version.isdecimal() or len(version) > 9 or int(version) < 1:
            return _error(422, "Некорректная версия")
        return await research_response(request, "read", notes.revision, uid, int(version))

    @router.post("/drafts")
    async def post_draft(request: Request):
        if not allowed(request):
            return _error(403, "Черновики доступны только на сайте Логоса")
        token = request.cookies.get(_COOKIE)
        if not token:
            return _error(401, "Сессия редактора недействительна")
        payload, error = await _read_json(request, _MAX_INITIAL_DRAFT_BODY, legacy_limit=_MAX_CREATE_DRAFT_BODY)
        if error is not None:
            return error
        if not isinstance(payload, dict):
            return _error(422, "Укажите название, адрес и при необходимости категорию черновика")
        initial = "uid" in payload
        required = _INITIAL_DRAFT_REQUIRED if initial else {"slug", "title"}
        allowed_fields = _INITIAL_DRAFT_FIELDS if initial else required | {"category_id"}
        if not required <= payload.keys() <= allowed_fields:
            return _error(422, "Укажите название, адрес и при необходимости категорию черновика")
        try:
            result, created = await run_in_threadpool(_create_draft, token, payload)
        except EditorPermissionDenied:
            return _error(403, "Недостаточно редакционных полномочий")
        except EditorAccessDenied:
            return _error(401, "Сессия редактора недействительна")
        except DraftCreationConflict:
            return _initial_conflict_response()
        except PublicationSlugTaken:
            return _error(409, "Этот адрес материала уже занят")
        except DraftCategoryInvalid:
            return _error(422, "Выберите существующую категорию")
        except DraftImageInvalid as exc:
            return _error(422, str(exc))
        except (ValueError, RecursionError):
            return _error(422, "Проверьте название, адрес, текст и метаданные черновика" if initial
                          else "Проверьте название и адрес черновика")
        except SQLAlchemyError:
            return _error(503, "Не удалось создать черновик")
        if not initial:
            return JSONResponse({"publication_id": str(result.publication_id), "version": result.version},
                                status_code=201, headers=_PRIVATE_HEADERS)
        return JSONResponse(_initial_draft_value(result), status_code=201 if created else 200, headers=_PRIVATE_HEADERS)

    @router.post("/drafts/{publication_id}/initial-status")
    async def initial_status(request: Request, publication_id: str):
        if not allowed(request):
            return _error(403, "Черновики доступны только на сайте Логоса")
        token = request.cookies.get(_COOKIE)
        if not token:
            return _error(401, "Сессия редактора недействительна")
        payload, error = await _read_json(request, _MAX_INITIAL_DRAFT_BODY)
        if error is not None:
            return error
        if (request.query_params or not isinstance(payload, dict)
                or not _INITIAL_DRAFT_REQUIRED <= payload.keys() <= _INITIAL_DRAFT_FIELDS):
            return _error(422, "Передайте исходный запрос создания черновика")
        try:
            result = await run_in_threadpool(_initial_status, token, publication_id, payload)
        except EditorPermissionDenied:
            return _error(403, "Недостаточно редакционных полномочий")
        except EditorAccessDenied:
            return _error(401, "Сессия редактора недействительна")
        except DraftCreationAbsent:
            return JSONResponse({"detail": "Черновик не найден", "code": "draft_creation_absent"},
                                status_code=404, headers=_PRIVATE_HEADERS)
        except DraftCreationConflict:
            return _initial_conflict_response()
        except (ValueError, RecursionError):
            return _error(422, "Передайте исходный запрос создания черновика")
        except (DraftNotFound, SQLAlchemyError):
            # Unavailable or inconsistent state is not authoritative absence.
            return _error(503, "Не удалось проверить создание черновика")
        return JSONResponse(_initial_draft_value(result), headers=_PRIVATE_HEADERS)

    @router.get("/drafts/{publication_id}")
    async def get_draft(request: Request, publication_id: str):
        if not allowed(request, same_origin_read=True):
            return _error(403, "Черновики доступны только на сайте Логоса")
        query = request.query_params.multi_items()
        if query and query != [("view", "preview")]:
            return _error(422, "Для просмотра допустим только параметр view=preview")
        return await draft_response(request, publication_id, preview=bool(query))

    # M09: existing draft permission, exact expected actor and private note ownership.
    from components import editorial_note_transfer as note_transfer

    def _private_article_operation(token, expected_actor, publication_id, operation, *args):
        with Database.connect_database(editor=True) as db, db.begin():
            uid = _publication_id(publication_id)
            context = require_editor_permission(db, token, "write", uid)
            if context.uid != expected_actor:
                raise research.ResearchActorMismatch()
            result = operation(db, context.uid, uid, *args)
            after = require_editor_permission(db, token, "write", uid)
            if after.uid != expected_actor or resolve_editor(db, token) != expected_actor:
                raise EditorAccessDenied()
            return result

    async def _note_transfer_response(request, publication_id, operation):
        if not allowed(request, same_origin_read=request.method == "GET"):
            return _error(403, "Перенос доступен только на сайте Логоса")
        token = request.cookies.get(_COOKIE)
        if not token:
            return _error(401, "Сессия редактора недействительна")
        actors = request.headers.getlist("x-logos-research-actor")
        try:
            if len(actors) != 1 or request.headers.get("content-encoding"):
                raise ValueError()
            actor = research._uid(actors[0])
            if operation == "transfer":
                if request.query_params:
                    raise ValueError()
                # Body is bounded; actor and draft ACL are checked before any DB mutation.
                with_payload, error = await _read_json(request, 16384)
                if error is not None:
                    return error
                args = (with_payload,)
            else:
                params = dict(request.query_params)
                if len(request.query_params.multi_items()) != 2 or set(params) != {"note_id", "version"}:
                    raise ValueError()
                v = params["version"]
                if not v.isascii() or not v.isdecimal() or len(v)>9 or int(v)<1:
                    raise ValueError()
                args = (params["note_id"], int(v))
            service = note_transfer.transfer if operation == "transfer" else (lambda db, owner, uid, *values: note_transfer.preview(db, owner, *values))
            result = await run_in_threadpool(_private_article_operation, token, actor, publication_id, service, *args)
        except EditorPermissionDenied:
            return _error(403, "Недостаточно редакционных полномочий")
        except EditorAccessDenied:
            return _error(401, "Сессия редактора недействительна")
        except (DraftNotFound, research.ResearchNotFound):
            return _error(404, "Черновик или версия заметки недоступны")
        except research.ResearchActorMismatch:
            return JSONResponse({"code":"research_actor_mismatch"},status_code=409,headers=_PRIVATE_HEADERS)
        except DraftConflict as exc:
            return JSONResponse({"code":"draft_version_conflict","current_version":exc.current_version},status_code=409,headers=_PRIVATE_HEADERS)
        except note_transfer.NoteTransferStateConflict as exc:
            return JSONResponse({"code":"draft_state_conflict","current_version":exc.current_version,
                                 "current_state_version":exc.current_state_version,"status":exc.status},status_code=409,headers=_PRIVATE_HEADERS)
        except research.ResearchConflict:
            return _error(409, "Не подтверждён перенос: проверьте состояние черновика")
        except (ValueError,TypeError,RecursionError):
            return _error(422, "Проверьте редакцию заметки, выделение и сохранённый HTML")
        except SQLAlchemyError:
            return _error(503, "Перенос временно недоступен")
        return JSONResponse(result,headers=_PRIVATE_HEADERS)

    @router.get("/drafts/{publication_id}/note-transfer/source")
    async def note_transfer_source(request: Request, publication_id: str):
        return await _note_transfer_response(request,publication_id,"preview")

    @router.post("/drafts/{publication_id}/note-transfer")
    async def transfer_note(request: Request, publication_id: str):
        return await _note_transfer_response(request,publication_id,"transfer")

    # M10 uses the same article-scoped frozen-actor transaction as M09.
    from components import editorial_change_proposals as proposals

    async def _proposal_response(request, publication_id, operation, *args):
        if not allowed(request, same_origin_read=request.method == "GET"):
            return _error(403, "Предложения доступны только на сайте Логоса")
        token = request.cookies.get(_COOKIE)
        if not token:
            return _error(401, "Сессия редактора недействительна")
        actors = request.headers.getlist("x-logos-research-actor")
        try:
            if len(actors) != 1 or request.headers.get("content-encoding"):
                raise ValueError()
            actor = research._uid(actors[0])
            params = dict(request.query_params)
            if len(params) != len(request.query_params.multi_items()) or (params and operation is not proposals.listing):
                raise ValueError()
            if operation is proposals.listing:
                args = (*args, params)
            elif request.method == "POST":
                payload, error = await _read_json(request, _MAX_DRAFT_BODY if operation is proposals.create else 16384)
                if error is not None:
                    return error
                args = (*args, payload)
            result = await run_in_threadpool(_private_article_operation, token, actor, publication_id, operation, *args)
        except EditorPermissionDenied:
            return _error(403, "Недостаточно редакционных полномочий")
        except EditorAccessDenied:
            return _error(401, "Сессия редактора недействительна")
        except (DraftNotFound, research.ResearchNotFound):
            return _error(404, "Черновик или предложение недоступны")
        except research.ResearchActorMismatch:
            return JSONResponse({"code":"research_actor_mismatch"},status_code=409,headers=_PRIVATE_HEADERS)
        except DraftConflict as exc:
            return JSONResponse({"code":"draft_version_conflict","current_version":exc.current_version},status_code=409,headers=_PRIVATE_HEADERS)
        except research.ResearchConflict:
            return _error(409, "Не подтверждена редакция или идентификатор предложения")
        except (ValueError,TypeError,RecursionError):
            return _error(422, "Проверьте редакцию и HTML предложения")
        except SQLAlchemyError:
            return _error(503, "Предложения временно недоступны")
        return JSONResponse(result,headers=_PRIVATE_HEADERS)

    @router.get("/drafts/{publication_id}/proposals")
    async def list_proposals(request: Request, publication_id: str):
        return await _proposal_response(request,publication_id,proposals.listing)

    @router.get("/drafts/{publication_id}/proposals/{proposal_id}")
    async def read_proposal(request: Request, publication_id: str, proposal_id: str):
        return await _proposal_response(request,publication_id,proposals.detail,proposal_id)

    @router.post("/drafts/{publication_id}/proposals")
    async def create_proposal(request: Request, publication_id: str):
        return await _proposal_response(request,publication_id,proposals.create)

    @router.post("/drafts/{publication_id}/proposals/{proposal_id}/decision")
    async def decide_proposal(request: Request, publication_id: str, proposal_id: str):
        return await _proposal_response(request,publication_id,proposals.decision,proposal_id)

    async def history_response(request, publication_id, version=None):
        if not allowed(request, same_origin_read=True):
            return _error(403, "Черновики доступны только на сайте Логоса")
        token = request.cookies.get(_COOKIE)
        if not token:
            return _error(401, "Сессия редактора недействительна")
        query = request.query_params.multi_items()
        if query and (version is not None or len(query) != 1 or query[0][0] != "before"):
            return _error(422, "Для списка версий допустим только один параметр before")
        try:
            result = await run_in_threadpool(_history, token, publication_id,
                                             before=query[0][1] if query else None, version=version)
        except EditorPermissionDenied:
            return _error(403, "Недостаточно редакционных полномочий")
        except EditorAccessDenied:
            return _error(401, "Сессия редактора недействительна")
        except DraftNotFound:
            return _error(404, "Черновик или версия не найдены")
        except ValueError:
            return _error(422, "Некорректная версия черновика")
        except SQLAlchemyError:
            return _error(503, "Черновики временно недоступны")
        return JSONResponse(result, headers=_PRIVATE_HEADERS)

    @router.get("/drafts/{publication_id}/revisions")
    async def list_revisions(request: Request, publication_id: str):
        return await history_response(request, publication_id)

    @router.get("/drafts/{publication_id}/revisions/{version}")
    async def get_revision(request: Request, publication_id: str, version: str):
        return await history_response(request, publication_id, version)

    @router.put("/drafts/{publication_id}")
    async def put_draft(request: Request, publication_id: str):
        if not allowed(request):
            return _error(403, "Черновики доступны только на сайте Логоса")
        if not request.cookies.get(_COOKIE):
            return _error(401, "Сессия редактора недействительна")
        payload, error = await _read_json(request, _MAX_DRAFT_BODY)
        if error is not None:
            return error
        if not isinstance(payload, dict) or not {"expected_version", "title", "content"} <= payload.keys() <= {"expected_version", "title", "content", "restore_metadata_version", "cover_asset_id"}:
            return _error(422, "Нужны версия, название и текст черновика")
        return await draft_response(request, publication_id, payload)

    @router.post("/drafts/{publication_id}/publish")
    async def publish(request: Request, publication_id: str):
        if not allowed(request):
            return _error(403, "Публикация доступна только на сайте Логоса")
        if not request.cookies.get(_COOKIE):
            return _error(401, "Сессия редактора недействительна")
        payload, error = await _read_json(request, _MAX_BODY)
        if error is not None:
            return error
        if (not isinstance(payload, dict) or "expected_version" not in payload
                or set(payload) - {"expected_version", "include_images", "expected_state_version"}
                or type(payload.get("include_images", False)) is not bool):
            return _error(422, "Укажите проверенную версию и подтвердите иллюстрации отдельно")
        return await draft_response(request, publication_id, payload, publish=True)

    @router.post("/drafts/{publication_id}/lifecycle")
    async def change_lifecycle(request: Request, publication_id: str):
        if not allowed(request):
            return _error(403, "Управление публикацией доступно только на сайте Логоса")
        token = request.cookies.get(_COOKIE)
        if not token:
            return _error(401, "Сессия редактора недействительна")
        payload, error = await _read_json(request, MAX_METADATA_BYTES)
        if error is not None:
            return error
        required = {"operation", "expected_version", "expected_state_version"}
        if not isinstance(payload, dict) or not required <= payload.keys() <= required | {"version", "category_id", "metadata"}:
            return _error(422, "Укажите операцию и обе проверенные версии")
        if payload["operation"] not in ("withdraw", "archive", "unarchive", "restore_version", "category", "metadata") or ("version" in payload) != (payload["operation"] == "restore_version") or ("category_id" in payload) != (payload["operation"] == "category") or ("metadata" in payload) != (payload["operation"] == "metadata"):
            return _error(422, "Некорректная операция")
        try:
            result = await run_in_threadpool(_lifecycle, token, publication_id, payload)
        except EditorPermissionDenied:
            return _error(403, "Недостаточно редакционных полномочий")
        except EditorAccessDenied:
            return _error(401, "Сессия редактора недействительна")
        except DraftNotFound:
            return _error(404, "Материал или версия не найдены")
        except DraftConflict as exc:
            return JSONResponse({"detail": str(exc), "current_version": exc.current_version}, status_code=409, headers=_PRIVATE_HEADERS)
        except ValueError:
            return _error(422, "Операция недоступна для текущего состояния")
        except SQLAlchemyError:
            return _error(503, "Не удалось изменить состояние материала")
        return JSONResponse({"publication_id": str(result.publication_id), "version": result.version,
                             "title":result.title, "content":result.content, "published_version":result.published_version,
                             "state_version":result.state_version, "status":result.status, "category_id": str(result.category_id) if result.category_id else None, "metadata": result.metadata, "cover_asset_id":str(result.cover_asset_id) if result.cover_asset_id else None}, headers=_PRIVATE_HEADERS)

    @router.get("/drafts/{publication_id}/workflow")
    @router.post("/drafts/{publication_id}/workflow")
    async def workflow(request: Request, publication_id: str):
        if not allowed(request, same_origin_read=request.method=="GET"):
            return _error(403, "Редакционная проверка доступна только на сайте Логоса")
        token=request.cookies.get(_COOKIE)
        if not token:return _error(401, "Сессия редактора недействительна")
        payload=None
        if request.method=="POST":
            payload,error=await _read_json(request,4096)
            if error is not None:return error
            required={"operation","expected_version","expected_state_version","expected_workflow_version"}
            if not isinstance(payload,dict) or not required<=payload.keys()<=required|{"note","scheduled_at","include_images"}:
                return _error(422, "Укажите проверенные версии и редакционное решение")
            operation=payload["operation"]
            if not isinstance(operation,str) or operation not in {"submit","approve","reject","withdraw","schedule"} or ("scheduled_at" in payload)!=(operation=="schedule") or ("include_images" in payload and operation not in {"approve","schedule"}):
                return _error(422, "Некорректная операция")
        elif request.query_params:
            return _error(422, "Некорректные параметры")
        try:
            result=await run_in_threadpool(_workflow,token,publication_id,payload)
        except EditorPermissionDenied:
            return _error(403, "Недостаточно редакционных полномочий")
        except EditorAccessDenied:
            return _error(401, "Сессия редактора недействительна")
        except DraftNotFound:
            return _error(404, "Материал не найден")
        except WorkflowConflict as exc:
            return _error(409,str(exc))
        except (PrivateDraftImages,DraftImageInvalid,ValueError) as exc:
            return _error(422,str(exc))
        except SQLAlchemyError:
            return _error(503, "Редакционная проверка временно недоступна")
        return JSONResponse(result,headers=_PRIVATE_HEADERS)

    @router.get("/drafts/{publication_id}/published-revisions")
    async def published_revisions(request: Request, publication_id: str):
        if not allowed(request, same_origin_read=True):
            return _error(403, "История доступна только на сайте Логоса")
        token = request.cookies.get(_COOKIE)
        if not token:
            return _error(401, "Сессия редактора недействительна")
        query = request.query_params.multi_items()
        if query and (len(query) != 1 or query[0][0] != "before"):
            return _error(422, "Некорректный курсор")
        try:
            result = await run_in_threadpool(_published_history, token, publication_id, int(query[0][1]) if query else None)
        except EditorPermissionDenied:
            return _error(403, "Недостаточно редакционных полномочий")
        except EditorAccessDenied:
            return _error(401, "Сессия редактора недействительна")
        except DraftNotFound:
            return _error(404, "Материал не найден")
        except ValueError:
            return _error(422, "Некорректный курсор")
        except SQLAlchemyError:
            return _error(503, "История недоступна")
        return JSONResponse(result, headers=_PRIVATE_HEADERS)

    def admin_call(token, operation, *args):
        with Database.connect_database(editor=True) as db, db.begin():
            return operation(db, token, *args)

    async def admin_response(request, operation, *args, read=False):
        if not allowed(request, same_origin_read=read):
            return _error(403, "Доступно только на сайте Логоса")
        token = request.cookies.get(_COOKIE)
        if not token:
            return _error(401, "Сессия редактора недействительна")
        try:
            result = await run_in_threadpool(admin_call, token, operation, *args)
            return JSONResponse(result, headers=_PRIVATE_HEADERS)
        except EditorPermissionDenied:
            return _error(403, "Недостаточно редакционных полномочий")
        except EditorAccessDenied:
            return _error(401, "Сессия редактора недействительна")
        except LookupError:
            return _error(404, "Запись не найдена")
        except IntegrityError:
            return _error(409, "Логин или допуск уже существует")
        except (ValueError, KeyError, TypeError):
            return _error(422, "Проверьте параметры операции")
        except SQLAlchemyError:
            return _error(503, "Операция временно недоступна")

    def get_context(db, token):
        context = require_editor_permission(db, token)
        return {"uid": str(context.uid), "role": context.role, "permissions": context.permissions}

    @router.get("/me")
    async def get_editor_context(request: Request):
        return await admin_response(request, get_context, read=True)

    @router.get("/users")
    async def get_editor_users(request: Request):
        raw = request.query_params.get("before")
        try:
            before = UUID(raw) if raw else None
        except ValueError:
            return _error(422, "Некорректный курсор")
        return await admin_response(request, editor_admin.list_users, before, read=True)

    @router.post("/users")
    async def create_editor_user(request: Request):
        if not allowed(request):
            return _error(403, "Доступно только на сайте Логоса")
        payload, error = await _read_json(request, 4096)
        if error is not None:
            return error
        required = {"role", "login", "password"}
        if (not isinstance(payload, dict) or set(payload) not in (required | {"name"}, required | {"existing_uid"})
                or not all(isinstance(value, str) for value in payload.values())):
            return _error(422, "Проверьте параметры пользователя")
        return await admin_response(request, editor_admin.create_user, payload)

    @router.post("/users/{uid}")
    async def change_editor_user(request: Request, uid: UUID):
        if not allowed(request):
            return _error(403, "Доступно только на сайте Логоса")
        payload, error = await _read_json(request, 4096)
        if error is not None:
            return error
        fields = {"role": {"role"}, "block": {"blocked"}, "password": {"login", "password"},
                  "name": {"name"}, "revoke": set()}
        action = payload.get("action") if isinstance(payload, dict) else None
        if not isinstance(action, str) or action not in fields or set(payload) != fields[action] | {"action"}:
            return _error(422, "Проверьте параметры операции")
        return await admin_response(request, editor_admin.change_user, uid, payload)

    @router.get("/users/{uid}/sessions")
    async def get_editor_sessions(request: Request, uid: UUID):
        return await admin_response(request, editor_admin.list_sessions, uid, read=True)

    @router.delete("/users/{uid}/sessions/{sid}")
    async def revoke_editor_user_session(request: Request, uid: UUID, sid: UUID):
        return await admin_response(request, editor_admin.revoke_session, uid, sid)

    @router.get("/audit")
    async def get_editor_audit(request: Request):
        raw = request.query_params.get("before")
        if raw and (not raw.isascii() or not raw.isdecimal() or len(raw)>18):
            return _error(422, "Некорректный курсор")
        return await admin_response(request, editor_admin.list_audit, int(raw) if raw else None, read=True)

    def media_call(token, action, operation, *args):
        with Database.connect_database(editor=True) as db, db.begin():
            require_editor_permission(db, token, action)
            return operation(db, *args)

    async def media_action(request, operation, *args, read=False):
        if not allowed(request, same_origin_read=read):
            return _error(403, "Доступно только на сайте Логоса")
        token = request.cookies.get(_COOKIE)
        if not token:
            return _error(401, "Сессия редактора недействительна")
        try:
            result = await run_in_threadpool(media_call, token, "media_read" if read else "media_write", operation, *args)
            return JSONResponse(result, headers=_PRIVATE_HEADERS)
        except EditorPermissionDenied:
            return _error(403, "Недостаточно редакционных полномочий")
        except EditorAccessDenied:
            return _error(401, "Сессия редактора недействительна")
        except (MediaInUse, MediaVersionConflict):
            return _error(409, "Файл используется, изменён или отсутствует")
        except (ValueError, KeyError, TypeError):
            return _error(422, "Проверьте параметры операции")
        except SQLAlchemyError:
            return _error(503, "Медиатека временно недоступна")

    @router.get("/media/{asset_id}/usage")
    async def asset_usage(request: Request, asset_id: UUID):
        return await media_action(request, media_usage, asset_id, read=True)

    @router.put("/media/{asset_id}/metadata")
    async def asset_metadata(request: Request, asset_id: UUID):
        if not allowed(request):
            return _error(403, "Доступно только на сайте Логоса")
        payload, error = await _read_json(request, 4096)
        if error is not None:
            return error
        if not isinstance(payload, dict):
            return _error(422, "Проверьте параметры")
        return await media_action(request, update_metadata, asset_id, payload)

    def remove_media(db, asset_id, version):
        delete_unused_media(db, asset_id, version)
        return {"deleted": True}

    @router.delete("/media/{asset_id}/remove")
    async def asset_delete(request: Request, asset_id: UUID):
        if not allowed(request):
            return _error(403, "Доступно только на сайте Логоса")
        payload, error = await _read_json(request, 256)
        if error is not None:
            return error
        if not isinstance(payload, dict) or set(payload) != {"expected_version"}:
            return _error(422, "Проверьте версию файла")
        return await media_action(request, remove_media, asset_id, payload["expected_version"])

    @router.get("/media/{asset_id}/download")
    async def pdf_download(request: Request, asset_id: UUID):
        if not allowed(request, same_origin_read=True):
            return _error(403, "Доступно только на сайте Логоса")
        token = request.cookies.get(_COOKIE)
        if not token:
            return _error(401, "Сессия редактора недействительна")
        try:
            file = await run_in_threadpool(media_call, token, "media_read", read_private_pdf, asset_id)
        except EditorPermissionDenied:
            return _error(403, "Недостаточно редакционных полномочий")
        except EditorAccessDenied:
            return _error(401, "Сессия редактора недействительна")
        except SQLAlchemyError:
            return _error(503, "Медиатека временно недоступна")
        if file is None:
            return _error(404, "Документ не найден")
        return Response(bytes(file), media_type="application/octet-stream", headers={
            **_PRIVATE_HEADERS, "Content-Disposition": 'attachment; filename="document.pdf"',
            "X-Robots-Tag": "noindex, nofollow", "Cross-Origin-Resource-Policy": "same-origin"})

    @router.post("/categories/{category_id}/cover")
    async def category_cover(request: Request, category_id: UUID):
        from components.editorial_categories import CategoryConflict
        if not allowed(request):
            return _error(403, "Доступно только на сайте Логоса")
        payload, error = await _read_json(request, 2048)
        if error is not None:
            return error
        if not isinstance(payload, dict):
            return _error(422, "Проверьте параметры")
        token = request.cookies.get(_COOKIE)
        if not token:
            return _error(401, "Сессия редактора недействительна")
        try:
            result = await run_in_threadpool(media_call, token, "category", change_category_cover, category_id, payload)
            return JSONResponse(result, headers=_PRIVATE_HEADERS)
        except EditorPermissionDenied:
            return _error(403, "Недостаточно редакционных полномочий")
        except EditorAccessDenied:
            return _error(401, "Сессия редактора недействительна")
        except CategoryConflict:
            return _error(409, "Рубрика изменена")
        except LookupError:
            return _error(404, "Рубрика не найдена")
        except ValueError:
            return _error(422, "Проверьте параметры обложки")
        except SQLAlchemyError:
            return _error(503, "Рубрика временно недоступна")

    return router
