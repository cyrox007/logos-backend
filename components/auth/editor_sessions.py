"""Редакторские сессии. Ни ID пользователя, ни старая роль не заменяют вход."""
from __future__ import annotations

import hashlib
import re
import secrets
from datetime import timedelta
from uuid import UUID, uuid4

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from sqlalchemy import Uuid, and_, column, delete, exists, func, insert, literal, or_, select, table, update
from sqlalchemy.orm import Session

EDITOR_SESSION_LIFETIME = timedelta(hours=8)
REMEMBERED_SESSION_LIFETIME = timedelta(days=30)
REMEMBERED_IDLE_LIFETIME = timedelta(days=7)
_IDLE_RENEW_THRESHOLD = timedelta(days=6)
_TOKEN = re.compile(r"logos_ed_[0-9a-f]{64}")
_ACCESS_KEY = re.compile(r"logos_key_[0-9a-f]{64}")
_GRANTS = table(
    "editor_grants", column("user_uid", Uuid), column("access_key_digest"),
    column("login_name"), column("password_digest"), column("blocked"),
)
_USERS = table("users", column("uid", Uuid), column("is_deleted"))
_SESSIONS = table(
    "editor_sessions", column("token_digest"), column("user_uid", Uuid),
    column("expires_at"), column("idle_expires_at"), column("revoked_at"),
)


class EditorAccessDenied(PermissionError):
    """Нет действующей редакционной сессии или явно выданного доступа."""


def _digest(token: str) -> str:
    if not isinstance(token, str) or len(token) != 73 or _TOKEN.fullmatch(token) is None:
        raise EditorAccessDenied("Нет действующей редакционной сессии")
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def _eligible_grants():
    return _GRANTS.join(_USERS, (_USERS.c.uid == _GRANTS.c.user_uid) & _GRANTS.c.blocked.is_(False))


def issue_after_verified_login(session: Session, verified_user_uid: UUID, *, remember=False) -> str:
    """Вызывать только после надёжного входа; не передавать ID из HTTP-тела."""
    if not isinstance(verified_user_uid, UUID) or type(remember) is not bool:
        raise EditorAccessDenied("Нет действующей редакционной сессии")
    token = "logos_ed_" + secrets.token_hex(32)
    digest = _digest(token)
    expiry = func.now() + (REMEMBERED_SESSION_LIFETIME if remember else EDITOR_SESSION_LIFETIME)
    idle = func.now() + REMEMBERED_IDLE_LIFETIME if remember else literal(None)
    # Вставка от текущего явного допуска. Каскадный FK не позволяет сохранить
    # сессию для удалённого допуска, в том числе при параллельном отзыве.
    row = session.execute(insert(_SESSIONS).from_select(
        ("token_digest", "user_uid", "expires_at", "idle_expires_at"),
        select(literal(digest), _GRANTS.c.user_uid, expiry, idle)
        .select_from(_eligible_grants()).where(
            _GRANTS.c.user_uid == verified_user_uid, _USERS.c.is_deleted.is_(False),
        ),
    ).returning(_SESSIONS.c.user_uid)).scalar_one_or_none()
    if row is None:
        raise EditorAccessDenied("Нет действующей редакционной сессии")
    return token


def _session_validity():
    return (
        _SESSIONS.c.revoked_at.is_(None),
        _SESSIONS.c.expires_at > func.statement_timestamp(),
        or_(_SESSIONS.c.idle_expires_at.is_(None),
            _SESSIONS.c.idle_expires_at > func.statement_timestamp()),
    )


def _session_filters(digest):
    eligible = exists(select(1).select_from(_eligible_grants()).where(
        _GRANTS.c.user_uid == _SESSIONS.c.user_uid, _USERS.c.is_deleted.is_(False),
    ))
    return (_SESSIONS.c.token_digest == digest, *_session_validity(), eligible)


def _idle_due():
    return and_(
        _SESSIONS.c.idle_expires_at.is_not(None),
        _SESSIONS.c.idle_expires_at < func.least(
            _SESSIONS.c.expires_at, func.statement_timestamp() + _IDLE_RENEW_THRESHOLD,
        ),
    )


def resolve_editor(session: Session, token: str) -> UUID:
    match = session.execute(select(_SESSIONS.c.user_uid).where(
        *_session_filters(_digest(token)),
    )).scalar_one_or_none()
    if match is None:
        raise EditorAccessDenied("Нет действующей редакционной сессии")
    return match


def resolve_editor_idle(session: Session, token: str) -> tuple[UUID, bool]:
    """Read the current session and renewal eligibility under the grant lock."""
    row = session.execute(select(_SESSIONS.c.user_uid, _idle_due()).where(
        *_session_filters(_digest(token)),
    )).one_or_none()
    if row is None:
        raise EditorAccessDenied("Нет действующей редакционной сессии")
    return row[0], bool(row[1])


def renew_editor_idle(session: Session, token: str, uid: UUID) -> None:
    """Only after successful grant/role/owner checks; never resurrect expiry."""
    # Grant is locked by require_editor_permission, in the same order as
    # password/role revocation. An intervening logout must not be undone.
    renewed = session.execute(update(_SESSIONS).where(
        *_session_filters(_digest(token)), _SESSIONS.c.user_uid == uid, _idle_due(),
    ).values(
        idle_expires_at=func.least(
            _SESSIONS.c.expires_at, func.statement_timestamp() + REMEMBERED_IDLE_LIFETIME,
        ),
    ).returning(_SESSIONS.c.user_uid)).scalar_one_or_none()
    if renewed != uid:
        raise EditorAccessDenied("Нет действующей редакционной сессии")


def revoke_editor_session(session: Session, token: str) -> bool:
    row = session.execute(update(_SESSIONS).where(
        _SESSIONS.c.token_digest == _digest(token), _SESSIONS.c.revoked_at.is_(None),
    ).values(revoked_at=func.now()).returning(_SESSIONS.c.user_uid)).scalar_one_or_none()
    return row is not None


def rotate_editor_access_key(session: Session, user_uid: UUID) -> str:
    """Закрытая операторская операция. Не создаёт редакторский допуск."""
    if not isinstance(user_uid, UUID):
        raise EditorAccessDenied("Нет действующего допуска редактора")
    key = "logos_key_" + secrets.token_hex(32)
    digest = hashlib.sha256(key.encode("ascii")).hexdigest()
    editor = session.execute(update(_GRANTS).where(
        _GRANTS.c.user_uid == user_uid, _GRANTS.c.blocked.is_(False),
        exists(select(1).where(_USERS.c.uid == user_uid, _USERS.c.is_deleted.is_(False))),
    ).values(access_key_digest=digest).returning(_GRANTS.c.user_uid)).scalar_one_or_none()
    if editor is None:
        raise EditorAccessDenied("Нет действующего допуска редактора")

    session.execute(update(_SESSIONS).where(
        _SESSIONS.c.user_uid == editor, _SESSIONS.c.revoked_at.is_(None),
    ).values(revoked_at=func.statement_timestamp()))
    return key


def login_with_editor_access_key(session: Session, access_key: str) -> str:
    """Проверить персональный ключ и выдать сессию в одной транзакции."""
    denied = EditorAccessDenied("Недействительный ключ редактора")
    if not isinstance(access_key, str) or len(access_key) != 74 or _ACCESS_KEY.fullmatch(access_key) is None:
        raise denied
    digest = hashlib.sha256(access_key.encode("ascii")).hexdigest()
    # Операторская ротация и вход сериализуются на строке допуска.
    editor = session.execute(select(_GRANTS.c.user_uid).select_from(_eligible_grants()).where(
        _GRANTS.c.access_key_digest == digest, _USERS.c.is_deleted.is_(False),
    ).with_for_update(of=_GRANTS)).scalar_one_or_none()
    if editor is None:
        raise denied
    return issue_after_verified_login(session, editor)


_LOGIN = re.compile(r"[a-z0-9][a-z0-9_.-]{2,63}")
_BROWSER = re.compile(r"[0-9a-f]{64}")
_PASSWORDS = PasswordHasher(time_cost=2, memory_cost=19456, parallelism=1)
_DUMMY_PASSWORD_DIGEST = _PASSWORDS.hash(secrets.token_hex(32))
QR_LIFETIME = timedelta(minutes=3)
_QR = table(
    "editor_qr_logins", column("request_id", Uuid), column("browser_digest"),
    column("expires_at"), column("approved_session"),
)


def _lock_editor_grant(session, uid, *extra):
    return session.execute(select(_GRANTS.c.user_uid).select_from(_eligible_grants()).where(
        _GRANTS.c.user_uid == uid, _USERS.c.is_deleted.is_(False), *extra,
    ).with_for_update(of=_GRANTS)).scalar_one_or_none()


def set_editor_password(session: Session, uid: UUID, login: str, password: str) -> None:
    """Операторская установка; не выдаёт допуск и не использует старый users.password."""
    login = login.strip().lower()
    if not _LOGIN.fullmatch(login) or not 12 <= len(password) <= 128:
        raise ValueError("Логин: 3–64 латинских символа; пароль: 12–128 символов.")
    if _lock_editor_grant(session, uid) is None:
        raise EditorAccessDenied("Нет действующего допуска редактора")
    session.execute(update(_GRANTS).where(_GRANTS.c.user_uid == uid).values(
        login_name=login, password_digest=_PASSWORDS.hash(password),
    ))
    session.execute(update(_SESSIONS).where(
        _SESSIONS.c.user_uid == uid, _SESSIONS.c.revoked_at.is_(None),
    ).values(revoked_at=func.statement_timestamp()))


def login_with_editor_password(session: Session, login, password, *, remember=False) -> str:
    denied = EditorAccessDenied("Неверный логин или пароль")
    if not isinstance(login, str) or len(login) > 64 or not isinstance(password, str) or not 1 <= len(password) <= 128:
        raise denied
    login = login.strip().lower()
    match = None
    if _LOGIN.fullmatch(login):
        match = session.execute(select(_GRANTS.c.user_uid, _GRANTS.c.password_digest)
            .select_from(_eligible_grants()).where(_GRANTS.c.login_name == login,
                                                  _USERS.c.is_deleted.is_(False))).one_or_none()
    try:
        _PASSWORDS.verify(match.password_digest if match else _DUMMY_PASSWORD_DIGEST, password)
    except (InvalidHashError, VerificationError, UnicodeError):
        raise denied from None
    if not match or _lock_editor_grant(session, match.user_uid,
            _GRANTS.c.login_name == login, _GRANTS.c.password_digest == match.password_digest) is None:
        raise denied
    return issue_after_verified_login(session, match.user_uid, remember=remember)


def _browser_digest(secret):
    if isinstance(secret, str) and _BROWSER.fullmatch(secret):
        return hashlib.sha256(secret.encode("ascii")).hexdigest()
    raise EditorAccessDenied("Запрос QR больше недоступен")


def _active_qr(request_id):
    return (_QR.c.request_id == request_id, _QR.c.expires_at > func.statement_timestamp())


def qr_confirmation_code(request_id: UUID) -> str:
    return f"{request_id.int % 1000000:06d}"


def start_qr_login(session: Session, old_browser=None):
    if isinstance(old_browser, str) and _BROWSER.fullmatch(old_browser):
        session.execute(delete(_QR).where(_QR.c.browser_digest == _browser_digest(old_browser)))
    session.execute(delete(_QR).where(_QR.c.expires_at <= func.statement_timestamp()))
    request_id, secret = uuid4(), secrets.token_hex(32)
    session.execute(insert(_QR).values(
        request_id=request_id, browser_digest=_browser_digest(secret),
        expires_at=func.statement_timestamp() + QR_LIFETIME,
    ))
    return request_id, secret


def preview_qr_login(session: Session, request_id: UUID, token: str) -> str | None:
    resolve_editor(session, token)
    match = session.execute(select(_QR.c.request_id).where(
        *_active_qr(request_id), _QR.c.approved_session.is_(None),
    )).scalar_one_or_none()
    return qr_confirmation_code(match) if match else None


def approve_qr_login(session: Session, request_id: UUID, token: str) -> bool:
    uid = resolve_editor(session, token)
    if _lock_editor_grant(session, uid) is None:
        raise EditorAccessDenied("Нет действующей редакционной сессии")
    resolve_editor(session, token)
    return session.execute(update(_QR).where(
        *_active_qr(request_id), _QR.c.approved_session.is_(None),
    ).values(approved_session=_digest(token)).returning(_QR.c.request_id)).scalar_one_or_none() is not None


def finish_qr_login(session: Session, request_id: UUID, browser_secret: str):
    filters = (*_active_qr(request_id), _QR.c.browser_digest == _browser_digest(browser_secret))
    qr = session.execute(select(_QR.c.approved_session).where(*filters)).one_or_none()
    if qr is None:
        return "gone", None
    if qr.approved_session is None:
        return "pending", None

    s = _SESSIONS
    valid_approval = (s.c.token_digest == qr.approved_session, *_session_validity())
    uid = session.execute(select(s.c.user_uid).where(*valid_approval)).scalar_one_or_none()
    if uid is None or _lock_editor_grant(session, uid) is None:
        return "gone", None
    # Recheck after acquiring the grant; password reset also locks this grant.
    approval = session.execute(select(s.c.user_uid).where(
        *valid_approval, s.c.user_uid == uid,
    ).with_for_update()).scalar_one_or_none()
    if approval is None:
        return "gone", None
    used = session.execute(delete(_QR).where(
        *filters, _QR.c.approved_session == qr.approved_session,
    ).returning(_QR.c.request_id)).scalar_one_or_none()
    return ("signed_in", issue_after_verified_login(session, uid)) if used else ("gone", None)
