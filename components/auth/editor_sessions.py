"""Редакторские сессии. Ни ID пользователя, ни старая роль не заменяют вход."""
from __future__ import annotations

import hashlib
import re
import secrets
from datetime import timedelta
from uuid import UUID

from sqlalchemy import Uuid, column, exists, func, insert, literal, select, table, update
from sqlalchemy.orm import Session

EDITOR_SESSION_LIFETIME = timedelta(hours=8)
_TOKEN = re.compile(r"logos_ed_[0-9a-f]{64}")
_ACCESS_KEY = re.compile(r"logos_key_[0-9a-f]{64}")
_GRANTS = table("editor_grants", column("user_uid", Uuid), column("access_key_digest"))
_USERS = table("users", column("uid", Uuid), column("is_deleted"))
_SESSIONS = table(
    "editor_sessions", column("token_digest"), column("user_uid", Uuid),
    column("expires_at"), column("revoked_at"),
)


class EditorAccessDenied(PermissionError):
    """Нет действующей редакционной сессии или явно выданного доступа."""


def _digest(token: str) -> str:
    if not isinstance(token, str) or len(token) != 73 or _TOKEN.fullmatch(token) is None:
        raise EditorAccessDenied("Нет действующей редакционной сессии")
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def _eligible_grants():
    return _GRANTS.join(_USERS, _USERS.c.uid == _GRANTS.c.user_uid)


def issue_after_verified_login(session: Session, verified_user_uid: UUID) -> str:
    """Вызывать только после надёжного входа; не передавать ID из HTTP-тела."""
    if not isinstance(verified_user_uid, UUID):
        raise EditorAccessDenied("Нет действующей редакционной сессии")
    token = "logos_ed_" + secrets.token_hex(32)
    digest = _digest(token)
    expiry = func.now() + EDITOR_SESSION_LIFETIME
    # Вставка от текущего явного допуска. Каскадный FK не позволяет сохранить
    # сессию для удалённого допуска, в том числе при параллельном отзыве.
    row = session.execute(insert(_SESSIONS).from_select(
        ("token_digest", "user_uid", "expires_at"),
        select(literal(digest), _GRANTS.c.user_uid, expiry)
        .select_from(_eligible_grants()).where(
            _GRANTS.c.user_uid == verified_user_uid, _USERS.c.is_deleted.is_(False),
        ),
    ).returning(_SESSIONS.c.user_uid)).scalar_one_or_none()
    if row is None:
        raise EditorAccessDenied("Нет действующей редакционной сессии")
    return token


def resolve_editor(session: Session, token: str) -> UUID:
    digest = _digest(token)
    match = session.execute(select(_SESSIONS.c.user_uid).where(
        _SESSIONS.c.token_digest == digest, _SESSIONS.c.revoked_at.is_(None),
        _SESSIONS.c.expires_at > func.statement_timestamp(),
        exists(select(1).select_from(_eligible_grants()).where(
            _GRANTS.c.user_uid == _SESSIONS.c.user_uid, _USERS.c.is_deleted.is_(False),
        )),
    )).scalar_one_or_none()
    if match is None:
        raise EditorAccessDenied("Нет действующей редакционной сессии")
    return match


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
        _GRANTS.c.user_uid == user_uid,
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
