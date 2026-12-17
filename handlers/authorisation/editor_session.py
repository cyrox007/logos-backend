"""HTTP-граница редакторской сессии, отдельно от прежней авторизации."""

from base64 import b64encode
import json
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
from sqlalchemy.exc import SQLAlchemyError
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
    CategoryLimitReached, CategorySlugTaken, DraftCategoryInvalid, DraftConflict, DraftImageInvalid, DraftNotFound, PrivateDraftImages,
    PublicationSlugTaken, create_draft, create_editor_category, list_draft_revisions,
    list_editor_drafts, list_editor_materials, publish_draft, read_draft, read_draft_revision, render_draft_html, save_draft,
)
from components.editorial_media import (
    MAX_IMAGE_BYTES, MediaLibraryFull, list_editor_media, prepare_editor_image, read_editor_image, store_editor_image,
)
from database import Database

_COOKIE = "__Secure-logos-editor"
_COOKIE_PATH = "/api/editor"
_QR_PATH = _COOKIE_PATH + "/session/qr"
_QR_COOKIE = "__Secure-logos-qr"
_MAX_BODY = 256
_MAX_DRAFT_BODY = 1600 * 1024
_MAX_CREATE_DRAFT_BODY = 4096
_PRIVATE_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


class _LoginBudget:
    """Ограниченный бюджет процесса. На входном прокси нужна общая квота."""

    def __init__(self):
        self._lock = Lock()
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
            if used >= 8 or self._total >= 60:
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


def _new_qr(origin, old_browser):
    with Database.connect_database(editor=True) as db, db.begin():
        request_id, secret = start_qr_login(db, old_browser)
    # Фрагмент не попадает в HTTP-запросы. Секрет браузера в QR не передаётся.
    url = f"{origin}/editor#qr={request_id}"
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


async def _read_json(request, limit):
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        return None, _error(415, "Ожидается JSON")
    body, error = await _read_body(request, limit)
    if error is not None:
        return None, error
    try:
        return json.loads(body), None
    except (ValueError, RecursionError):
        return None, _error(400, "Не удалось прочитать запрос")


def _publication_id(value):
    try:
        return UUID(value)
    except ValueError:
        raise DraftNotFound("Черновик не найден") from None


def _draft(token, publication_id, payload=None, *, preview=False):
    with Database.connect_database(editor=True) as db, db.begin():
        editor_uid = resolve_editor(db, token)
        uid = _publication_id(publication_id)
        if payload is None:
            current = read_draft(db, uid)
            return (current, render_draft_html(db, current.content)) if preview else current
        result = save_draft(db, uid, editor_uid=editor_uid, **payload)
        # Операция могла ждать освобождения строки; при отзыве откатываем запись.
        resolve_editor(db, token)
        return result


def _publish(token, publication_id, payload):
    with Database.connect_database(editor=True) as db, db.begin():
        return publish_draft(db, _publication_id(publication_id),
                             expected_version=payload["expected_version"], editor_token=token,
                             include_images=payload.get("include_images", False))


def _create_draft(token, payload):
    with Database.connect_database(editor=True) as db, db.begin():
        resolve_editor(db, token)
        result = create_draft(db, **payload)
        resolve_editor(db, token)
        return result


def _create_category(token, payload):
    with Database.connect_database(editor=True) as db, db.begin():
        resolve_editor(db, token)
        result = create_editor_category(db, **payload)
        resolve_editor(db, token)
        return result


def _list_drafts(token, before, status=None, category=None, publication_id=None):
    with Database.connect_database(editor=True) as db, db.begin():
        resolve_editor(db, token)
        result = (list_editor_drafts(db, before=before) if status is None
                  else list_editor_materials(db, before=before, status=status, category_id=category,
                                             publication_id=publication_id))
        resolve_editor(db, token)
        return result


def _list_media(token, before):
    with Database.connect_database(editor=True) as db, db.begin():
        resolve_editor(db, token)
        result = list_editor_media(db, before=before)
        resolve_editor(db, token)
        return result


def _preview_media(token, raw_id):
    with Database.connect_database(editor=True) as db, db.begin():
        resolve_editor(db, token)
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
        resolve_editor(db, token)


def _save_media(token, raw, mime, filename):
    image = prepare_editor_image(raw, mime, filename)
    with Database.connect_database(editor=True) as db, db.begin():
        resolve_editor(db, token)
        result = store_editor_image(db, image)
        resolve_editor(db, token)
        return result


def _history(token, publication_id, *, before=None, version=None):
    with Database.connect_database(editor=True) as db, db.begin():
        resolve_editor(db, token)
        uid = _publication_id(publication_id)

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


def build_router(origin):
    parts = _origin_parts(origin)
    if parts is None:
        return None

    router = APIRouter(prefix=_COOKIE_PATH, include_in_schema=False)
    budget = _LoginBudget()
    qr_budget = _LoginBudget()
    login_slots = CapacityLimiter(2)
    upload_slots = CapacityLimiter(2)

    def allowed(request, *, same_origin_read=False):
        if request.url.scheme != "https" or request.url.netloc != parts.netloc:
            return False
        supplied = request.headers.getlist("origin")
        return supplied == [origin] or (
            same_origin_read and not supplied
            and request.headers.getlist("sec-fetch-site") == ["same-origin"]
        )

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
            payload, secret = await run_in_threadpool(_new_qr, origin, request.cookies.get(_QR_COOKIE))
        except SQLAlchemyError:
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
        except EditorAccessDenied:
            return _error(401, "Сессия редактора недействительна")
        except DraftNotFound:
            return _error(404, "Черновик не найден")
        except DraftConflict as exc:
            return JSONResponse({"detail": str(exc), "current_version": exc.current_version},
                                status_code=409, headers=_PRIVATE_HEADERS)
        except (DraftImageInvalid, PrivateDraftImages) as error:
            return _error(422, str(error))
        except ValueError:
            return _error(422, "Проверьте версию, название и текст" if publish
                          else "Проверьте версию, название и размер текста")
        except SQLAlchemyError:
            return _error(503, "Черновики временно недоступны")
        value = {"publication_id": str(result.publication_id), "version": result.version}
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
        except EditorAccessDenied:
            return _error(401, "Сессия редактора недействительна")
        except ValueError:
            return _error(422, "Некорректный курсор списка черновиков")
        except (DraftNotFound, SQLAlchemyError):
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
        except EditorAccessDenied:
            return _error(401, "Сессия редактора недействительна")
        except ValueError:
            return _error(422, "Проверьте материал, рубрику, статус или курсор списка")
        except (DraftNotFound, SQLAlchemyError):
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
        if query and (len(query) != 1 or query[0][0] != "before"):
            return _error(422, "Для списка медиа допустим только один параметр before")
        try:
            result = await run_in_threadpool(_list_media, token, query[0][1] if query else None)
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
        if mime not in {"image/png", "image/jpeg"} or request.headers.get("content-encoding"):
            return _error(415, "Допустимы только PNG и JPEG")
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

    @router.post("/drafts")
    async def post_draft(request: Request):
        if not allowed(request):
            return _error(403, "Черновики доступны только на сайте Логоса")
        token = request.cookies.get(_COOKIE)
        if not token:
            return _error(401, "Сессия редактора недействительна")
        payload, error = await _read_json(request, _MAX_CREATE_DRAFT_BODY)
        if error is not None:
            return error
        required = {"slug", "title"}
        if not isinstance(payload, dict) or not (required <= payload.keys() <= required | {"category_id"}):
            return _error(422, "Укажите название, адрес и при необходимости категорию черновика")
        try:
            result = await run_in_threadpool(_create_draft, token, payload)
        except EditorAccessDenied:
            return _error(401, "Сессия редактора недействительна")
        except PublicationSlugTaken:
            return _error(409, "Этот адрес материала уже занят")
        except DraftCategoryInvalid:
            return _error(422, "Выберите существующую категорию")
        except ValueError:
            return _error(422, "Проверьте название и адрес черновика")
        except SQLAlchemyError:
            return _error(503, "Не удалось создать черновик")
        return JSONResponse({"publication_id": str(result.publication_id), "version": result.version},
                            status_code=201, headers=_PRIVATE_HEADERS)

    @router.get("/drafts/{publication_id}")
    async def get_draft(request: Request, publication_id: str):
        if not allowed(request, same_origin_read=True):
            return _error(403, "Черновики доступны только на сайте Логоса")
        query = request.query_params.multi_items()
        if query and query != [("view", "preview")]:
            return _error(422, "Для просмотра допустим только параметр view=preview")
        return await draft_response(request, publication_id, preview=bool(query))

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
        if not isinstance(payload, dict) or set(payload) != {"expected_version", "title", "content"}:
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
                or set(payload) - {"expected_version", "include_images"}
                or type(payload.get("include_images", False)) is not bool):
            return _error(422, "Укажите проверенную версию и подтвердите иллюстрации отдельно")
        return await draft_response(request, publication_id, payload, publish=True)

    return router
