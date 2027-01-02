"""Хранилище и публикация редакционных черновиков. Не является HTTP API."""
from __future__ import annotations

import re
import json
from hashlib import sha256
from dataclasses import dataclass
from html import escape
from html.parser import HTMLParser
from datetime import datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy import DateTime, Integer, String, Uuid, and_, case, column, func, insert, or_, select, table, tuple_, update
from sqlalchemy.dialects.postgresql import JSONB, insert as pg_insert
from components.editorial_metadata import snapshot_metadata, safe_url
from unicodedata import category as unicode_category
from urllib.parse import urlsplit
from sqlalchemy.orm import Session

from components.auth.editor_sessions import resolve_editor
from components.flow_lanes import lane_markers

_MAX_VERSION = 2_147_483_647
_MAX_CONTENT_BYTES = 512 * 1024
_HISTORY_PAGE_SIZE = 20
_DRAFT_PAGE_SIZE = 20
_MAX_DRAFT_IMAGES = 48
_EDITOR_IMAGE_ATTRIBUTE = 'data-logos-editor-image'
_PUBLICATION_SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_READING_ANCHOR = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*")
_READING_ANCHOR_PREFIX = "logos-section-"
CATEGORY_LIMIT = 1000
CATEGORY = table(
    "categories", column("id", Uuid), column("slug"), column("parent_id", Uuid),
    column("title"), column("description"), column("seo_title"), column("seo_description"),
    column("is_visible"), column("sort_order", Integer), column("category_version", Integer),
)
_PUBLICATIONS = table(
    "publications", column("id", Uuid), column("is_published"),
    column("draft_version", Integer), column("title"), column("content"),
    column("published_at"), column("updated_at", DateTime(timezone=True)),
    column("slug"), column("source_type"), column("category_id", Uuid),
    column("published_version", Integer), column("publication_state_version", Integer),
    column("archived_at", DateTime(timezone=True)), column("draft_category_id", Uuid), column("owner_uid", Uuid), column("draft_cover_asset_id", Uuid), column("published_cover_asset_id", Uuid),
    column("editorial_metadata", JSONB(none_as_null=True)), column("edition_published_at", DateTime(timezone=True)),
    column("creation_request_hash", String(64)),
)
_REVISIONS = table(
    "publication_draft_revisions", column("publication_id", Uuid), column("version", Integer),
    column("editor_uid", Uuid), column("title"), column("content"),
    column("created_at", DateTime(timezone=True)), column("cover_asset_id", Uuid), column("editorial_metadata", JSONB(none_as_null=True)),
)

_PUBLISHED_REVISIONS = table(
    "publication_published_revisions", column("publication_id", Uuid), column("version", Integer),
    column("title"), column("content"), column("category_id", Uuid), column("published_at", DateTime(timezone=True)),
    column("editorial_metadata", JSONB(none_as_null=True)), column("cover_asset_id", Uuid),
)


@dataclass(frozen=True)
class Draft:
    publication_id: UUID
    version: int
    title: str
    content: str
    published_version: int | None = None
    state_version: int = 0
    status: str = "draft"
    category_id: UUID | None = None
    metadata: dict | None = None
    cover_asset_id: UUID | None = None


class DraftNotFound(LookupError):
    """Материал недоступен для этой операции."""


class PrivateDraftImages(ValueError):
    """Закрытые изображения нельзя публиковать через текстовый маршрут."""


class DraftImageInvalid(ValueError):
    """Изображение не прошло проверку редакционного каталога."""


class DraftCreationAbsent(Exception):
    """The supplied creation UUID is not present at the authoritative read."""


class DraftCreationConflict(Exception):
    """The supplied creation identity or request cannot be confirmed."""


class DraftConflict(Exception):
    def __init__(self, current_version: int):
        super().__init__("Черновик уже изменён. Загрузите текущую версию перед сохранением.")
        self.current_version = current_version


def _read(session: Session, publication_id: UUID, *, lock: bool) -> Draft:
    pub, rev = _PUBLICATIONS.c, _REVISIONS.c
    q = select(pub.draft_version, pub.title, pub.content, pub.published_version,
               pub.publication_state_version, pub.archived_at, pub.is_published, pub.draft_category_id, pub.editorial_metadata, pub.draft_cover_asset_id,
               (pub.published_at <= func.now()).label("visible")).where(pub.id == publication_id)
    row = session.execute(q.with_for_update() if lock else q).one_or_none()
    if row is None:
        raise DraftNotFound("Черновик не найден")
    version, title, content, published_version, state_version, archived_at, is_published, draft_category_id, metadata, cover_asset_id, visible = row
    if version != 0:
        title, content, metadata = session.execute(select(rev.title, rev.content, rev.editorial_metadata).where(
            rev.publication_id == publication_id, rev.version == version,
        )).one()
    status = "archived" if archived_at is not None else ("published" if visible and is_published else
              "pending" if is_published else "withdrawn" if published_version is not None else "draft")
    return Draft(publication_id, version, title, content, published_version, state_version, status, draft_category_id, metadata, cover_asset_id)


def read_draft(session: Session, publication_id: UUID) -> Draft:
    """Вызывающий код обязан отдельно проверить редакционные права."""
    return _read(session, publication_id, lock=False)


def parse_editor_cursor(value):
    try:
        if len(value) > 80:
            raise ValueError
        raw_date, raw_id = value.split("|")
        stamp = datetime.fromisoformat(raw_date)
        uid = UUID(raw_id)
        if stamp.tzinfo != timezone.utc or stamp.isoformat() != raw_date or str(uid) != raw_id:
            raise ValueError
        return stamp, uid
    except (ValueError, OverflowError):
        raise ValueError("Некорректный курсор") from None


def list_editor_drafts(session: Session, *, before: str | None, owner_uid=None):
    """Формат существующего списка черновиков сохраняется."""
    return _editor_publication_list(session, before=before, status="draft", extended=False, owner_uid=owner_uid)


def list_editor_materials(
    session: Session, *, before: str | None, status: str, category_id: UUID | None = None,
    publication_id: UUID | None = None, owner_uid: UUID | None = None, direct_scope: bool = False,
):
    """Метаданные редакционного списка без текста материалов и персональных данных."""
    if status not in {"all", "draft", "published", "pending", "withdrawn", "archived"}:
        raise ValueError("Некорректный статус материала")
    return _editor_publication_list(
        session, before=before, status=status, extended=True, category_id=category_id,
        publication_id=publication_id, owner_uid=owner_uid, direct_scope=direct_scope,
    )


def _editor_publication_list(
    session: Session, *, before: str | None, status: str, extended: bool, category_id: UUID | None = None,
    publication_id: UUID | None = None, owner_uid: UUID | None = None, direct_scope: bool = False,
):
    pub, rev = _PUBLICATIONS.c, _REVISIONS.c
    draft = and_(pub.is_published.is_(False), pub.published_version.is_(None), pub.archived_at.is_(None))
    public = and_(pub.is_published.is_(True), pub.published_at <= func.now())
    archived = pub.archived_at.is_not(None)
    withdrawn = and_(pub.is_published.is_(False), pub.published_version.is_not(None), pub.archived_at.is_(None))
    history = pub.draft_version > 0
    title = case((history, rev.title), else_=pub.title)
    changed = case((history, rev.created_at), else_=pub.updated_at)
    source = _PUBLICATIONS.outerjoin(_REVISIONS, and_(
        history, rev.publication_id == pub.id, rev.version == pub.draft_version,
    ))
    fields = [pub.id, title, pub.draft_version, changed]
    if extended:
        source = source.outerjoin(CATEGORY, CATEGORY.c.id == pub.category_id)
        fields += [
            case((archived, "archived"), (withdrawn, "withdrawn"), (draft, "draft"), (public, "published"), else_="pending"),
            case((public, pub.slug)),
            case((public, CATEGORY.c.slug)), pub.published_version, pub.publication_state_version,
        ]
        if direct_scope:
            fields += [pub.draft_category_id]
    q = select(*fields).select_from(source)
    if status == "pending":
        q = q.where(pub.is_published.is_(True), public.is_not(True))
    elif status != "all":
        q = q.where({"draft": draft, "published": public, "withdrawn": withdrawn, "archived": archived}[status])
    if direct_scope:
        # The editor explorer is a primary-category tree, including the true
        # uncategorized root. Filter in SQL before cursor/limit and owner ACL.
        q = q.where(pub.draft_category_id.is_(None) if category_id is None else pub.draft_category_id == category_id)
    elif category_id is not None:
        q = q.where(or_(pub.draft_category_id == category_id, case((history, rev.editorial_metadata),else_=pub.editorial_metadata).cast(JSONB).contains({'additional_category_ids':[str(category_id)]})))
    if publication_id is not None:
        q = q.where(pub.id == publication_id)
    if owner_uid is not None:
        q = q.where(pub.owner_uid == owner_uid)
    if before is not None:
        q = q.where(tuple_(changed, pub.id) < tuple_(*parse_editor_cursor(before)))
    rows = session.execute(q.order_by(changed.desc(), pub.id.desc()).limit(_DRAFT_PAGE_SIZE + 1)).all()
    items = []
    for row in rows[:_DRAFT_PAGE_SIZE]:
        uid, name, version, stamp, *metadata = row
        if name is None or stamp is None:
            raise DraftNotFound("Текущая версия материала недоступна")
        item = {"publication_id": str(uid), "title": name, "version": version,
                "updated_at": stamp.astimezone(timezone.utc).isoformat()}
        if extended:
            state, slug, category_slug, published_version, state_version = metadata[:5]
            item.update(status=state, slug=slug, category_slug=category_slug, published_version=published_version, state_version=state_version)
            if direct_scope:
                item["category_id"] = str(metadata[5]) if metadata[5] is not None else None
        items.append(item)
    next_before = None
    if len(rows) > _DRAFT_PAGE_SIZE:
        item = items[-1]
        next_before = item["updated_at"] + "|" + item["publication_id"]
    return {"items": items, "next_before": next_before}


def _draft_revisions(publication_id: UUID):
    pub, rev = _PUBLICATIONS.c, _REVISIONS.c
    return (rev.publication_id == pub.id, rev.version <= pub.draft_version), (
        pub.id == publication_id,
    )


def list_draft_revisions(session: Session, publication_id: UUID, *, before: int | None):
    """Только метаданные сохранённых версий; права проверяет вызывающий код."""
    pub, rev = _PUBLICATIONS.c, _REVISIONS.c
    revisions, draft = _draft_revisions(publication_id)
    if before is not None:
        if type(before) is not int or not 1 <= before <= _MAX_VERSION:
            raise ValueError("Некорректная версия черновика")
        revisions += (rev.version < before,)
    rows = session.execute(
        select(pub.draft_version, rev.version, rev.title, rev.created_at)
        .select_from(_PUBLICATIONS.outerjoin(_REVISIONS, and_(*revisions)))
        .where(*draft).order_by(rev.version.desc()).limit(_HISTORY_PAGE_SIZE + 1)
    ).all()
    if not rows:
        raise DraftNotFound("Черновик не найден")
    items = [{"version": version, "title": title, "created_at": created_at.isoformat()}
             for _, version, title, created_at in rows[:_HISTORY_PAGE_SIZE] if version is not None]
    return {"publication_id": str(publication_id), "current_version": rows[0].draft_version,
            "items": items, "next_before": items[-1]["version"] if len(rows) > _HISTORY_PAGE_SIZE else None}


def read_draft_revision(session: Session, publication_id: UUID, version: int):
    """Точная сохранённая версия без идентификатора редактора."""
    if type(version) is not int or not 1 <= version <= _MAX_VERSION:
        raise ValueError("Некорректная версия черновика")
    rev = _REVISIONS.c
    revisions, draft = _draft_revisions(publication_id)
    row = session.execute(
        select(rev.version, rev.title, rev.content, rev.created_at, rev.editorial_metadata, rev.cover_asset_id)
        .select_from(_PUBLICATIONS.join(_REVISIONS, and_(*revisions)))
        .where(*draft, rev.version == version)
    ).one_or_none()
    if row is None:
        raise DraftNotFound("Версия черновика не найдена")
    return {"publication_id": str(publication_id), "version": row.version, "title": row.title,
            "content": row.content, "created_at": row.created_at.isoformat(), "metadata": row.editorial_metadata,
            **({"cover_asset_id": str(row.cover_asset_id)} if row.cover_asset_id else {})}


class PublicationSlugTaken(Exception):
    """Адрес уже зарезервирован, существующий материал не меняем."""


def _draft_title(title):
    if not isinstance(title, str):
        raise ValueError("Название должно быть строкой")
    title = title.strip()
    if not title or len(title) > 255 or "\0" in title:
        raise ValueError("Некорректное название материала")
    title.encode("utf-8")
    return title


class DraftCategoryInvalid(ValueError):
    """Категория отсутствует или передан некорректный идентификатор."""


def _required_category(session: Session, value: str) -> UUID:
    if not isinstance(value, str) or len(value) != 36:
        raise DraftCategoryInvalid
    try:
        uid = UUID(value)
    except ValueError:
        raise DraftCategoryInvalid from None
    if str(uid) != value:
        raise DraftCategoryInvalid
    if session.execute(select(CATEGORY.c.id).where(CATEGORY.c.id == uid)
                       .with_for_update(read=True, key_share=True)).scalar_one_or_none() is None:
        raise DraftCategoryInvalid
    return uid


class CategorySlugTaken(Exception):
    """Рубрика с таким адресом уже существует."""


class CategoryLimitReached(Exception):
    """Новая рубрика превысит предел публичного каталога."""


def create_editor_category(session: Session, *, slug: str, title: str, parent_id: str | None = None):
    """Создать рубрику каталога; допуск и транзакция принадлежат вызывающему коду."""
    if not isinstance(slug, str) or len(slug) > 255 or not _PUBLICATION_SLUG.fullmatch(slug):
        raise ValueError("Некорректный адрес рубрики")
    if not isinstance(title, str):
        raise ValueError("Некорректное название рубрики")
    title = title.strip()
    if not title or len(title) > 50 or "\0" in title:
        raise ValueError("Некорректное название рубрики")
    title.encode("utf-8")
    # Параллельные создания не должны превысить предел публичного чтения.
    session.execute(select(func.pg_advisory_xact_lock(761005, 2)))
    parent = _required_category(session, parent_id) if parent_id is not None else None
    from components.editorial_categories import ALIASES
    if session.execute(select(ALIASES.c.slug).where(ALIASES.c.slug == slug)).first():
        raise CategorySlugTaken
    if parent is not None and not session.execute(select(CATEGORY.c.is_visible).where(CATEGORY.c.id == parent)).scalar_one():
        raise DraftCategoryInvalid
    if session.execute(select(func.count()).select_from(CATEGORY)).scalar_one() >= CATEGORY_LIMIT:
        raise CategoryLimitReached
    uid = session.execute(pg_insert(CATEGORY).values(
        id=uuid4(), slug=slug, title=title, parent_id=parent,
    ).on_conflict_do_nothing(index_elements=[CATEGORY.c.slug]).returning(CATEGORY.c.id)).scalar_one_or_none()
    if uid is None:
        raise CategorySlugTaken
    return {"id": str(uid), "slug": slug, "title": title, "parent_id": str(parent) if parent else None}


def _publication_slug(slug):
    if not isinstance(slug, str) or len(slug) > 255 or not _PUBLICATION_SLUG.fullmatch(slug):
        raise ValueError("Некорректный адрес материала")
    return slug


def _draft_content(content):
    if not isinstance(content, str):
        raise ValueError("Текст должен быть строкой")
    if "\0" in content or len(content.encode("utf-8")) > _MAX_CONTENT_BYTES:
        raise ValueError("Текст превышает допустимый размер или содержит недопустимый символ")
    return content


def _validate_draft_images(session, content, cover_asset_id=None):
    image_ids = _draft_image_ids(content)
    if cover_asset_id is not None:
        image_ids.add(cover_asset_id)
    if image_ids:
        # Медиатека использует этот модуль для редакционного курсора.
        from components.editorial_media import available_editor_images
        if available_editor_images(session, image_ids) != image_ids:
            raise DraftImageInvalid("Доступно только загруженное закрытое изображение PNG, JPEG или WebP")


def create_draft(session: Session, *, slug: str, title: str, category_id: str | None = None, owner_uid: UUID | None = None) -> Draft:
    """Создать пустой материал; допуск и транзакция принадлежат вызывающему коду."""
    title = _draft_title(title)
    slug = _publication_slug(slug)

    category = _required_category(session, category_id) if category_id is not None else None

    pub = _PUBLICATIONS.c
    result = session.execute(pg_insert(_PUBLICATIONS).values(
        id=uuid4(), slug=slug, title=title, content="", source_type="article",
        is_published=False, published_at=None, draft_version=0, category_id=category, draft_category_id=category, owner_uid=owner_uid,
    ).on_conflict_do_nothing(index_elements=[pub.slug]).returning(pub.id)).scalar_one_or_none()
    if result is None:
        raise PublicationSlugTaken
    return Draft(result, 0, title, "", category_id=category)


_KEEP_CATEGORY = object()
_KEEP_METADATA = object()
_KEEP_COVER = object()


def _creation_uid(value):
    if not isinstance(value, str) or len(value) != 36:
        raise ValueError("Некорректный идентификатор создания")
    uid = UUID(value)
    if str(uid) != value or uid.version != 4:
        raise ValueError("Некорректный идентификатор создания")
    return uid


def _initial_request_hash(uid, slug, title, content, category_id, metadata):
    # The digest identifies the request, not the normalized registry snapshot.
    # Keep the canonical representation identical for creation and verification.
    request = {"uid": uid, "slug": slug, "title": title, "content": content, "category_id": category_id}
    if metadata is not _KEEP_METADATA:
        request["metadata"] = metadata
    return sha256(json.dumps(request, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


def _initial_replay(session, uid, owner_uid, digest, slug, category_id):
    pub = _PUBLICATIONS.c
    row = session.execute(select(pub.owner_uid, pub.creation_request_hash, pub.slug,
                                 pub.draft_category_id, pub.draft_version, pub.publication_state_version,
                                 pub.is_published, pub.published_version, pub.archived_at)
                          .where(pub.id == uid).with_for_update()).one_or_none()
    if row is None:
        return None
    if (row.owner_uid != owner_uid or row.creation_request_hash != digest or row.slug != slug
            or str(row.draft_category_id) != str(category_id) or row.draft_version != 1
            or row.publication_state_version != 0 or row.is_published
            or row.published_version is not None or row.archived_at is not None):
        raise DraftCreationConflict
    return read_draft(session, uid)


def create_initial_draft(session: Session, *, uid: str, slug: str, title: str, content: str,
                         owner_uid: UUID, category_id: str | None = None, metadata=_KEEP_METADATA):
    """Save the first explicit draft revision and its request identity in one transaction.

    The caller checks create/write/media permissions. The UUID is the existing
    publication primary key, not another public or authorization identifier.
    Only the same owner and the exact original payload may replay unchanged v1.
    """
    identity = _creation_uid(uid)
    if not isinstance(owner_uid, UUID):
        raise ValueError("Не задан идентификатор редактора")
    slug = _publication_slug(slug)
    normalized_title = _draft_title(title)
    content = _draft_content(content)
    if metadata is not _KEEP_METADATA and not isinstance(metadata, dict):
        raise ValueError("Некорректные метаданные")
    digest = _initial_request_hash(uid, slug, title, content, category_id, metadata)
    replay = _initial_replay(session, identity, owner_uid, digest, slug, category_id)
    if replay is not None:
        return replay, False
    # Validate all mutable references before the first insert. Any later failure
    # is also rolled back with the caller's transaction.
    category = _required_category(session, category_id) if category_id is not None else None
    snapshot = None if metadata is _KEEP_METADATA else snapshot_metadata(session, metadata, None, identity)
    _validate_draft_images(session, content)
    pub = _PUBLICATIONS.c
    created = session.execute(pg_insert(_PUBLICATIONS).values(
        id=identity, slug=slug, title=normalized_title, content="", source_type="article",
        is_published=False, published_at=None, draft_version=0, category_id=category,
        draft_category_id=category, owner_uid=owner_uid, creation_request_hash=digest,
    ).on_conflict_do_nothing().returning(pub.id)).scalar_one_or_none()
    if created is None:
        # A concurrent committed insert may have claimed this UUID or slug.
        replay = _initial_replay(session, identity, owner_uid, digest, slug, category_id)
        if replay is None:
            raise DraftCreationConflict
        return replay, False
    result = save_draft(session, identity, expected_version=0, editor_uid=owner_uid,
                        title=normalized_title, content=content, metadata=snapshot,
                        _force_initial_version=True)
    return result, True


def verify_initial_draft(session: Session, *, publication_id: str, uid: str, owner_uid: UUID,
                         slug, title, content, category_id=None, metadata=_KEEP_METADATA) -> Draft:
    """Read the original first-save result or establish absence; never write.

    The frozen packet may be invalid for creation today (for example a registry
    entry was removed, or the original save returned a validation error).
    Verification hashes the original JSON and its canonical UUID without
    revalidating mutable business references or creating a draft. The same row
    lock used for replay prevents an existing result from changing during read.
    """
    identity = _creation_uid(uid)
    if _creation_uid(publication_id) != identity or not isinstance(owner_uid, UUID):
        raise ValueError("Некорректный идентификатор создания")
    digest = _initial_request_hash(uid, slug, title, content, category_id, metadata)
    replay = _initial_replay(session, identity, owner_uid, digest, slug, category_id)
    if replay is None:
        raise DraftCreationAbsent
    return replay


def save_draft(
    session: Session, publication_id: UUID, *, expected_version: int,
    editor_uid: UUID, title: str, content: str, category_id=_KEEP_CATEGORY,
    metadata=_KEEP_METADATA, restore_metadata_version=None, cover_asset_id=_KEEP_COVER,
    _force_initial_version=False,
) -> Draft:
    """Сохранить версию атомарно в транзакции вызывающего кода, не публикуя."""
    if type(expected_version) is not int or not 0 <= expected_version <= _MAX_VERSION:
        raise ValueError("Некорректная версия черновика")
    if not isinstance(editor_uid, UUID):
        raise ValueError("Не задан идентификатор редактора")
    title = _draft_title(title)
    content = _draft_content(content)
    if _force_initial_version and expected_version != 0:
        raise ValueError("Первое сохранение требует нулевой версии")

    current = _read(session, publication_id, lock=True)
    if current.status == "archived":
        raise ValueError("Восстановите материал из архива перед редактированием")
    if current.version != expected_version:
        raise DraftConflict(current.version)
    chosen_category = current.category_id if category_id is _KEEP_CATEGORY else (_required_category(session, str(category_id)) if category_id is not None else None)
    chosen_metadata = current.metadata if metadata is _KEEP_METADATA else metadata
    if restore_metadata_version is not None:
        chosen_metadata = read_draft_revision(session, publication_id, restore_metadata_version)["metadata"]
    chosen_cover = current.cover_asset_id if cover_asset_id is _KEEP_COVER else cover_asset_id
    if chosen_cover is not None and not isinstance(chosen_cover, UUID):
        try:
            chosen_cover = UUID(chosen_cover)
        except (ValueError, TypeError, AttributeError) as exc:
            raise DraftImageInvalid("Некорректная обложка") from exc
    _validate_draft_images(session, content, chosen_cover)
    if not _force_initial_version and (current.title, current.content, current.category_id, current.metadata, current.cover_asset_id) == (title, content, chosen_category, chosen_metadata, chosen_cover):
        return current
    if current.version == _MAX_VERSION:
        raise ValueError("Достигнут предел версий черновика")

    version = current.version + 1
    session.execute(insert(_REVISIONS).values(
        publication_id=publication_id, version=version, editor_uid=editor_uid, title=title, content=content, editorial_metadata=chosen_metadata, cover_asset_id=chosen_cover,
    ))
    session.execute(update(_PUBLICATIONS).where(_PUBLICATIONS.c.id == publication_id).values(draft_version=version, draft_category_id=chosen_category, draft_cover_asset_id=chosen_cover))
    return Draft(publication_id, version, title, content, current.published_version, current.state_version, current.status, chosen_category, chosen_metadata, chosen_cover)


def publish_draft(
    session: Session, publication_id: UUID, *, expected_version: int, editor_token: str,
    include_images: bool = False, expected_state_version: int | None = None,
    readability_reason=None,
) -> Draft:
    """Опубликовать только просмотренную версию; транзакция принадлежит вызывающему коду."""
    from components.auth.editor_permissions import require_editor_permission
    actor = require_editor_permission(session, editor_token, "publish", publication_id)
    if type(expected_version) is not int or not 0 <= expected_version <= _MAX_VERSION:
        raise ValueError("Некорректная версия черновика")

    current = _read(session, publication_id, lock=True)
    if current.version != expected_version:
        raise DraftConflict(current.version)
    if expected_state_version is None and current.state_version != 0:
        raise DraftConflict(current.version)
    if expected_state_version is not None and (type(expected_state_version) is not int or expected_state_version != current.state_version):
        raise DraftConflict(current.version)
    if current.status == "archived":
        raise ValueError("Восстановите материал из архива перед публикацией")
    if current.status == "published" and current.published_version == current.version:
        require_editor_permission(session, editor_token, "publish", publication_id)
        return current
    from components.editorial_workflow import before_direct_publish, after_direct_publish, reviewed_readability, record_readability, _permission
    from components.editorial_readability import analyze_draft, ReadabilityReviewRequired, review_reason
    from components.auth.editor_permissions import EditorPermissionDenied
    reason=review_reason(readability_reason)
    row = before_direct_publish(session, current, include_images)
    report,_=analyze_draft(session,current)
    reviewed=False
    if report['requires_review']:
        if reason:
            # Same transaction and exact locked draft. If publication fails,
            # the explicit acknowledgement is also rolled back.
            row=record_readability(session,current,row,actor.uid,reason,status='published')
            reviewed=True
        elif reviewed_readability(session,current,row):
            try:
                _permission(session,row['approved_by'],'review')
                reviewed=True
            except EditorPermissionDenied:
                pass
        if not reviewed:raise ReadabilityReviewRequired(report)
    result = _publish_locked(session, current, include_images=include_images,
        revalidate=lambda: require_editor_permission(session, editor_token, "publish", publication_id),
        readability_reviewed=reviewed,readability_report=report)
    after_direct_publish(session, current, row, actor.uid)
    return result


def _publish_locked(session, current, *, include_images, revalidate, readability_reviewed=False, readability_report=None):
    """One publication implementation; caller holds the publication row lock and checks authorization."""
    publication_id = current.publication_id
    if not current.title.strip() or not current.content.strip():
        raise ValueError("Для публикации нужны название и текст")

    from components.editorial_readability import analyze_draft, ReadabilityReviewRequired
    report=readability_report if readability_report is not None else analyze_draft(session,current)[0]
    if report['requires_review'] and readability_reviewed is not True:raise ReadabilityReviewRequired(report)

    image_ids = _draft_image_ids(current.content)
    if current.cover_asset_id is not None:
        image_ids.add(current.cover_asset_id)
    if image_ids and include_images is not True:
        raise PrivateDraftImages("Подтвердите публикацию иллюстраций вместе со статьёй")

    # Повторно проверяем текущий допуск после возможного ожидания блокировки.
    revalidate()
    if image_ids:
        from components.editorial_media import snapshot_editor_images
        snapshot_editor_images(session, publication_id, image_ids)
        revalidate()
    pub = _PUBLICATIONS.c
    published_at = session.execute(select(pub.published_at).where(pub.id == publication_id)).scalar_one()
    category_id = current.category_id
    stamp = session.execute(select(func.statement_timestamp())).scalar_one()
    session.execute(pg_insert(_PUBLISHED_REVISIONS).values(publication_id=publication_id, version=current.version,
        title=current.title, content=current.content, category_id=category_id, published_at=stamp, editorial_metadata=current.metadata, cover_asset_id=current.cover_asset_id).on_conflict_do_nothing())
    # Re-publishing the same stored version must not silently change its edition date.
    edition_stamp = session.execute(select(_PUBLISHED_REVISIONS.c.published_at).where(
        _PUBLISHED_REVISIONS.c.publication_id == publication_id, _PUBLISHED_REVISIONS.c.version == current.version
    )).scalar_one()
    session.execute(update(_PUBLICATIONS).where(pub.id == publication_id).values(
        title=current.title, content=current.content, category_id=category_id, is_published=True, published_version=current.version,
        publication_state_version=current.state_version + 1, editorial_metadata=current.metadata, edition_published_at=edition_stamp, published_cover_asset_id=current.cover_asset_id,
        published_at=published_at if published_at is not None and published_at <= stamp else stamp, updated_at=stamp,
    ))
    return Draft(publication_id, current.version, current.title, current.content, current.version, current.state_version + 1, "published", category_id, current.metadata, current.cover_asset_id)


def publication_lifecycle(session: Session, publication_id: UUID, *, operation: str,
                          expected_version: int, expected_state_version: int, editor_token: str,
                          version: int | None = None, category_id=_KEEP_CATEGORY, metadata=_KEEP_METADATA) -> Draft:
    editor_uid = resolve_editor(session, editor_token)
    current = _read(session, publication_id, lock=True)
    if type(expected_version) is not int or type(expected_state_version) is not int or (current.version, current.state_version) != (expected_version, expected_state_version):
        raise DraftConflict(current.version)
    resolve_editor(session, editor_token)
    pub = _PUBLICATIONS.c
    if operation == 'restore_version':
        if type(version) is not int or version < 0 or current.status == 'archived':
            raise ValueError('Некорректная версия')
        hist = _PUBLISHED_REVISIONS.c
        saved = session.execute(select(hist.title, hist.content, hist.category_id, hist.editorial_metadata,hist.cover_asset_id).where(hist.publication_id == publication_id, hist.version == version)).one_or_none()
        if saved is None:
            raise DraftNotFound('Опубликованная версия не найдена')
        return save_draft(session, publication_id, expected_version=current.version, editor_uid=editor_uid, title=saved.title, content=saved.content, category_id=saved.category_id, metadata=saved.editorial_metadata, cover_asset_id=saved.cover_asset_id)
    if operation == "metadata":
        if metadata is _KEEP_METADATA:
            raise ValueError("Укажите метаданные")
        return save_draft(session, publication_id, expected_version=current.version, editor_uid=editor_uid, title=current.title, content=current.content, metadata=snapshot_metadata(session, metadata, current.metadata, publication_id))
    if operation == "category":
        if category_id is _KEEP_CATEGORY:
            raise ValueError("Укажите рубрику")
        return save_draft(session, publication_id, expected_version=current.version, editor_uid=editor_uid, title=current.title, content=current.content, category_id=category_id)
    if operation == 'withdraw' and current.status in {'published', 'pending'}:
        values = {'is_published': False}
    elif operation == 'archive' and current.status != 'archived':
        values = {'is_published': False, 'archived_at': func.statement_timestamp()}
    elif operation == 'unarchive' and current.status == 'archived':
        values = {'is_published': False, 'archived_at': None}
    else:
        raise ValueError('Операция недоступна для текущего состояния')
    session.execute(update(_PUBLICATIONS).where(pub.id == publication_id).values(**values,
        publication_state_version=current.state_version + 1, updated_at=func.statement_timestamp()))
    return _read(session, publication_id, lock=False)


def list_published_revisions(session: Session, publication_id: UUID, before: int | None = None):
    current = _read(session, publication_id, lock=False)
    hist = _PUBLISHED_REVISIONS.c
    q = select(hist.version, hist.title, hist.published_at).where(hist.publication_id == publication_id)
    if before is not None:
        if type(before) is not int or before < 1:
            raise ValueError('Некорректный курсор')
        q = q.where(hist.version < before)
    rows = session.execute(q.order_by(hist.version.desc()).limit(_HISTORY_PAGE_SIZE + 1)).all()
    items = [{'version':row.version, 'title':row.title, 'published_at':row.published_at.isoformat() if row.published_at else None} for row in rows[:_HISTORY_PAGE_SIZE]]
    return {'publication_id':str(publication_id), 'published_version':current.published_version, 'items':items,
            'next_before':items[-1]['version'] if len(rows)>_HISTORY_PAGE_SIZE else None}


# Flow-graph nodes are the direct list items, numbered in topological order.
# Edges are passive pairs such as "1:2,1:3,2:4,3:4"; old flow lists are unchanged.
_FLOW_EDGE = re.compile(r"(1[0-2]|[1-9]):(1[0-2]|[1-9])")


def _flow_edges(value: str | None) -> tuple[str, int] | None:
    if not value or len(value) > 143:
        return None
    raw = value.split(",")
    if len(raw) > 24:
        return None
    edges = []
    for item in raw:
        pair = _FLOW_EDGE.fullmatch(item)
        if not pair:
            return None
        start, end = map(int, pair.groups())
        if start >= end:
            return None
        edges.append((start, end))
    if len(edges) != len(set(edges)):
        return None
    children = {end for _, end in edges}
    last = max(children)
    if children != set(range(2, last + 1)):
        return None
    return ",".join(f"{start}:{end}" for start, end in sorted(edges)), last


@dataclass
class _FlowList:
    offset: int
    edges: str
    expected_items: int
    items: int = 0
    nested: bool = False


class _ReadingHtml(HTMLParser):
    """Rebuild passive reading HTML and navigation strictly within Logos."""

    tags = frozenset({"p", "h2", "h3", "h4", "h5", "h6", "strong", "b", "em", "i",
                      "u", "s", "sub", "sup", "blockquote", "pre", "code", "ul", "ol", "li",
                      "table", "thead", "tbody", "tr", "th", "td", "figure", "figcaption"})
    hidden = frozenset({"script", "style", "iframe", "object", "svg", "math", "template", "noscript"})

    def __init__(self, *, collect_images=False, available_images=frozenset(), public_images=None, lane_positions=frozenset()):
        super().__init__(convert_charrefs=True)
        self.lane_positions = lane_positions
        self.parts = []
        self.suppressed = []
        self.collect_images = collect_images
        self.available_images = available_images
        self.public_images = public_images or {}
        self.image_ids = set()
        self.image_count = 0
        self.anchor_ids: set[str] = set()
        self.links: list[bool] = []
        self.link_open = False
        self.lists: list[tuple[str, _FlowList | None]] = []

    @staticmethod
    def _single_attribute(attrs, key):
        values = [value for name, value in attrs if name == key]
        return values[0] if len(values) == 1 and isinstance(values[0], str) else None

    @staticmethod
    def _anchor(value):
        if value and len(value) <= 64 and _READING_ANCHOR.fullmatch(value):
            return _READING_ANCHOR_PREFIX + value
        return None

    def _start_anchor_target(self, tag, attrs):
        anchor = self._anchor(self._single_attribute(attrs, "id"))
        if anchor is not None and anchor not in self.anchor_ids:
            self.anchor_ids.add(anchor)
            self.parts.append(f'<{tag} id="{anchor}">')
        else:
            self.parts.append(f"<{tag}>")

    @classmethod
    def _reading_href(cls, value):
        if not value:
            return None
        if value.startswith("#"):
            target = cls._anchor(value[1:])
            return "#" + target if target else None
        if not value.startswith("/catalog/") or len(value) > 250:
            return None
        parts = value.split("/")
        if len(parts) != 4 or any(not _PUBLICATION_SLUG.fullmatch(part) for part in parts[2:]):
            return None
        return value

    @staticmethod
    def _citation_href(value):
        # Explicit source citations are passive links, never fetched or embedded.
        # Keep the existing stricter default for unmarked article links.
        if (not value or not value.startswith("https://") or len(value) > 2048
                or any(c.isspace() or unicode_category(c) in {"Cc", "Cf"} for c in value)):
            return None
        try:
            parsed = urlsplit(value)
            if ("%" in parsed.netloc or "@" in parsed.netloc
                    or re.search(r"%(?:0[0-9a-f]|1[0-9a-f]|7f)", value, re.I)):
                return None
            return safe_url(value) or None
        except ValueError:
            return None

    def _editor_image(self, attrs):
        ids = [value for key, value in attrs if key == _EDITOR_IMAGE_ATTRIBUTE]
        if not ids:
            return
        alt = [value for key, value in attrs if key == "alt"]
        try:
            if len(ids) != 1 or len(alt) != 1 or not isinstance(ids[0], str) or not isinstance(alt[0], str):
                raise ValueError
            uid = UUID(ids[0])
            if str(uid) != ids[0] or len(alt[0]) > 300 or "\0" in alt[0]:
                raise ValueError
        except ValueError:
            raise DraftImageInvalid("Проверьте ссылку и альтернативный текст закрытого изображения") from None
        self.image_count += 1
        if self.image_count > _MAX_DRAFT_IMAGES:
            raise DraftImageInvalid(f"В черновик можно вставить до {_MAX_DRAFT_IMAGES} изображений")
        self.image_ids.add(uid)
        if uid in self.public_images:
            src = escape(self.public_images[uid], quote=True)
            self.parts.append(f'<img src="{src}" alt="{escape(alt[0], quote=True)}" loading="lazy">')
        elif uid in self.available_images:
            self.parts.append(f'<img src="/api/editor/media/{uid}/preview" alt="{escape(alt[0], quote=True)}" loading="lazy">')

    def handle_starttag(self, tag, attrs):
        if tag in self.hidden:
            self.suppressed.append(tag)
        elif not self.suppressed and tag == "img" and self.collect_images:
            self._editor_image(attrs)
        elif not self.suppressed and tag == "a":
            value = self._single_attribute(attrs, "href")
            href = self._reading_href(value)
            citation = False
            if href is None and self._single_attribute(attrs, "data-logos-citation") == "true":
                href = self._citation_href(value)
                citation = href is not None
            open_link = href is not None and not self.link_open
            self.links.append(open_link)
            if open_link:
                self.link_open = True
                marker = ' data-logos-citation="true" rel="noopener noreferrer"' if citation else ''
                self.parts.append(f'<a href="{escape(href, quote=True)}"{marker}>')
        elif not self.suppressed and (tag in self.tags or tag == "br"):
            if tag in {"h2", "h3", "h4", "h5", "h6", "p"}:
                self._start_anchor_target(tag, attrs)
            elif tag in {"ol", "ul"}:
                if self.lists and (parent := self.lists[-1][1]) is not None:
                    parent.nested = True
                kind = self._single_attribute(attrs, "data-logos-block")
                graph = None
                if tag == "ol" and kind == "flow-graph":
                    edges = _flow_edges(self._single_attribute(attrs, "data-logos-edges"))
                    if edges is not None:
                        graph = _FlowList(len(self.parts), *edges)
                self.lists.append((tag, graph))
                if tag == "ol" and kind == "flow":
                    self.parts.append('<ol data-logos-block="flow" role="list">')
                elif tag == "ol" and kind in {"flow-lanes", "flow-lane"} and self.getpos() in self.lane_positions:
                    self.parts.append(f'<ol data-logos-block="{kind}" role="list">')
                else:
                    self.parts.append(f"<{tag}>")
            elif tag == "li":
                if self.lists and (parent := self.lists[-1][1]) is not None:
                    parent.items += 1
                self._start_anchor_target(tag, attrs)
            elif tag == "table" and ("data-logos-block", "table") in attrs:
                self.parts.append('<table data-logos-block="table">')
            elif tag == "blockquote" and ("data-logos-block", "callout") in attrs:
                self.parts.append('<blockquote data-logos-block="callout">')
            else:
                self.parts.append(f"<{tag}>")

    def handle_endtag(self, tag):
        if self.suppressed:
            if tag == self.suppressed[-1]:
                self.suppressed.pop()
        elif tag == "a":
            if self.links and self.links.pop():
                self.link_open = False
                self.parts.append("</a>")
        elif tag in self.tags:
            if tag in {"ol", "ul"} and self.lists and self.lists[-1][0] == tag:
                _, graph = self.lists.pop()
                if graph is not None and not graph.nested and graph.items == graph.expected_items:
                    self.parts[graph.offset] = (
                        f'<ol data-logos-block="flow-graph" data-logos-edges="{graph.edges}" role="list">'
                    )
            self.parts.append(f"</{tag}>")

    def handle_data(self, data):
        if not self.suppressed:
            self.parts.append(escape(data))


def _parse_reading_html(content: str, **options) -> _ReadingHtml:
    _, lane_positions = lane_markers(content)
    parser = _ReadingHtml(lane_positions=lane_positions, **options)
    parser.feed(content)
    parser.close()
    return parser


def _draft_image_ids(content: str) -> set[UUID]:
    return _parse_reading_html(content, collect_images=True).image_ids


def render_draft_html(session: Session, content: str) -> str:
    """Закрытый предпросмотр. Ссылка строится сервером, пользовательский src не используется."""
    first = _parse_reading_html(content, collect_images=True)
    if not first.image_ids:
        return "".join(first.parts)
    from components.editorial_media import available_editor_images
    ids = available_editor_images(session, first.image_ids)
    return "".join(_parse_reading_html(content, collect_images=True, available_images=ids).parts)


def render_reading_html(content: str, *, public_images=None) -> str:
    """В читательской версии только ссылки на копии текущей статьи."""
    return "".join(_parse_reading_html(
        content, collect_images=bool(public_images), public_images=public_images,
    ).parts)
