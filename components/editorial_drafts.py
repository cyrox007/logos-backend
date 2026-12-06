"""Хранилище и публикация редакционных черновиков. Не является HTTP API."""
from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import Integer, Uuid, column, func, insert, select, table, update
from sqlalchemy.orm import Session

from components.auth.editor_sessions import resolve_editor

_MAX_VERSION = 2_147_483_647
_MAX_CONTENT_BYTES = 256 * 1024
_PUBLICATIONS = table(
    "publications", column("id", Uuid), column("is_published"),
    column("draft_version", Integer), column("title"), column("content"),
    column("published_at"), column("updated_at"),
)
_REVISIONS = table(
    "publication_draft_revisions", column("publication_id", Uuid), column("version", Integer),
    column("editor_uid", Uuid), column("title"), column("content"),
)


@dataclass(frozen=True)
class Draft:
    publication_id: UUID
    version: int
    title: str
    content: str


class DraftNotFound(LookupError):
    """Материал недоступен для этой операции."""


class DraftConflict(Exception):
    def __init__(self, current_version: int):
        super().__init__("Черновик уже изменён. Загрузите текущую версию перед сохранением.")
        self.current_version = current_version


def _read(session: Session, publication_id: UUID, *, lock: bool) -> Draft:
    pub, rev = _PUBLICATIONS.c, _REVISIONS.c
    q = select(pub.draft_version, pub.title, pub.content).where(
        pub.id == publication_id, pub.is_published.is_(False),
    )
    row = session.execute(q.with_for_update() if lock else q).one_or_none()
    if row is None:
        raise DraftNotFound("Черновик не найден")
    version, title, content = row
    if version != 0:
        title, content = session.execute(select(rev.title, rev.content).where(
            rev.publication_id == publication_id, rev.version == version,
        )).one()
    return Draft(publication_id, version, title, content)


def read_draft(session: Session, publication_id: UUID) -> Draft:
    """Вызывающий код обязан отдельно проверить редакционные права."""
    return _read(session, publication_id, lock=False)


def save_draft(
    session: Session, publication_id: UUID, *, expected_version: int,
    editor_uid: UUID, title: str, content: str,
) -> Draft:
    """Сохранить версию атомарно в транзакции вызывающего кода, не публикуя."""
    if type(expected_version) is not int or not 0 <= expected_version <= _MAX_VERSION:
        raise ValueError("Некорректная версия черновика")
    if not isinstance(editor_uid, UUID):
        raise ValueError("Не задан идентификатор редактора")
    if not isinstance(title, str) or not isinstance(content, str):
        raise ValueError("Название и текст должны быть строками")
    title = title.strip()
    if not title or len(title) > 255 or "\0" in title:
        raise ValueError("Некорректное название материала")
    if "\0" in content or len(content.encode("utf-8")) > _MAX_CONTENT_BYTES:
        raise ValueError("Текст превышает допустимый размер или содержит недопустимый символ")

    current = _read(session, publication_id, lock=True)
    if current.version != expected_version:
        raise DraftConflict(current.version)
    if (current.title, current.content) == (title, content):
        return current
    if current.version == _MAX_VERSION:
        raise ValueError("Достигнут предел версий черновика")

    version = current.version + 1
    session.execute(insert(_REVISIONS).values(
        publication_id=publication_id, version=version, editor_uid=editor_uid, title=title, content=content,
    ))
    session.execute(update(_PUBLICATIONS).where(_PUBLICATIONS.c.id == publication_id).values(draft_version=version))
    return Draft(publication_id, version, title, content)


def publish_draft(
    session: Session, publication_id: UUID, *, expected_version: int, editor_token: str,
) -> Draft:
    """Опубликовать только просмотренную версию; транзакция принадлежит вызывающему коду."""
    resolve_editor(session, editor_token)
    if type(expected_version) is not int or not 0 <= expected_version <= _MAX_VERSION:
        raise ValueError("Некорректная версия черновика")

    current = _read(session, publication_id, lock=True)
    if current.version != expected_version:
        raise DraftConflict(current.version)
    if not current.title.strip() or not current.content.strip():
        raise ValueError("Для публикации нужны название и текст")

    # Повторно проверяем текущий допуск после возможного ожидания блокировки.
    resolve_editor(session, editor_token)
    session.execute(update(_PUBLICATIONS).where(_PUBLICATIONS.c.id == publication_id).values(
        title=current.title, content=current.content, is_published=True,
        published_at=func.statement_timestamp(), updated_at=func.statement_timestamp(),
    ))
    return current
