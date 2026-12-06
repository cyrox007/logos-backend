"""HTTP-граница редакторской сессии, отдельно от прежней авторизации."""

import json
from threading import Lock
from time import monotonic
from urllib.parse import urlsplit

from anyio import fail_after
from fastapi import APIRouter, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.requests import ClientDisconnect

from components.auth.editor_sessions import (
    EDITOR_SESSION_LIFETIME,
    EditorAccessDenied,
    login_with_editor_access_key,
    revoke_editor_session,
)
from database import Database

_COOKIE = "__Secure-logos-editor"
_COOKIE_PATH = "/api/editor"
_MAX_BODY = 256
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


def _login(access_key):
    with Database.connect_database(editor=True) as db, db.begin():
        return login_with_editor_access_key(db, access_key)


def _logout(token):
    with Database.connect_database(editor=True) as db, db.begin():
        revoke_editor_session(db, token)


def build_router(origin):
    parts = _origin_parts(origin)
    if parts is None:
        return None

    router = APIRouter(prefix=_COOKIE_PATH, include_in_schema=False)
    budget = _LoginBudget()

    def allowed(request):
        return request.url.scheme == "https" and request.url.netloc == parts.netloc and (
            request.headers.getlist("origin") == [origin]
        )

    @router.post("/session")
    async def open_session(request: Request):
        if not allowed(request):
            return _error(403, "Вход редактора доступен только на сайте Логоса")
        delay = budget.retry_after(request.client.host if request.client else "")
        if delay is not None:
            return _error(429, "Слишком много попыток. Попробуйте позже", **{"Retry-After": str(delay)})
        if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
            return _error(415, "Ожидается JSON")
        body = bytearray()
        try:
            with fail_after(3):
                async for chunk in request.stream():
                    if len(chunk) + len(body) > _MAX_BODY:
                        return _error(413, "Слишком большой запрос")
                    body.extend(chunk)
            payload = json.loads(body)
        except (ValueError, RecursionError, ClientDisconnect, TimeoutError):
            return _error(400, "Не удалось прочитать запрос")
        if not isinstance(payload, dict) or set(payload) != {"access_key"}:
            return _error(400, "Укажите только ключ редактора")
        try:
            token = await run_in_threadpool(_login, payload["access_key"])
        except EditorAccessDenied:
            return _error(401, "Недействительный ключ редактора")
        except SQLAlchemyError:
            return _error(503, "Вход редактора временно недоступен")

        response = Response(status_code=204, headers=_PRIVATE_HEADERS)
        response.set_cookie(_COOKIE, token, max_age=int(EDITOR_SESSION_LIFETIME.total_seconds()),
                            path=_COOKIE_PATH, secure=True, httponly=True, samesite="strict")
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

    return router
