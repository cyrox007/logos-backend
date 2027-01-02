"""Закрытые изображения и метаданные медиатеки редактора."""

from datetime import timezone
from hashlib import sha256
from io import BytesIO
from unicodedata import category, normalize
from urllib.parse import unquote
from uuid import uuid4
from pypdf import PdfReader
from pypdf.errors import PdfReadError
from pypdf.generic import DictionaryObject, ArrayObject, IndirectObject

from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy import DateTime, LargeBinary, Uuid, column, func, insert, literal, select, table, tuple_, update, delete, or_, text

from components.editorial_drafts import parse_editor_cursor

MAX_IMAGE_BYTES = 4 * 1024 * 1024
MAX_LIBRARY_BYTES = 64 * 1024 * 1024
_FORMATS = {"image/png": ("PNG", "png"), "image/jpeg": ("JPEG", "jpg"), "image/webp": ("WEBP", "webp")}
_ALLOWED = frozenset(_FORMATS) | {"application/pdf"}
_PAGE_SIZE = 20
_MEDIA = table(
    "media_assets", column("id", Uuid), column("original_name"), column("mime_type"),
    column("size_bytes"), column("alt_text"), column("is_public"),
    column("created_at", DateTime(timezone=True)), column("extension"), column("storage_key"),
    column("sha256"), column("private_image", LargeBinary), column("rights_holder"),
    column("source_note"), column("metadata_version"), column("scope"), column("owner_uid", Uuid),
)


PUBLIC_IMAGE = table(
    "publication_image_snapshots", column("id", Uuid), column("publication_id", Uuid),
    column("source_asset_id", Uuid), column("mime_type"), column("size_bytes"),
    column("image_bytes", LargeBinary), column("alt_text"),
)


def snapshot_editor_images(session, publication_id, asset_ids):
    """Повторно используем уже подтверждённые неизменяемые копии этой статьи."""
    media_reference_guard(session)
    parent = PUBLIC_IMAGE.c
    source = _MEDIA.c
    for asset_id in sorted(asset_ids):
        if session.execute(select(parent.id).where(parent.publication_id == publication_id, parent.source_asset_id == asset_id)).scalar_one_or_none() is not None:
            continue
        row = session.execute(insert(PUBLIC_IMAGE).from_select(
            [parent.id, parent.publication_id, parent.source_asset_id, parent.mime_type,
             parent.size_bytes, parent.image_bytes, parent.alt_text],
            select(literal(uuid4(), Uuid), literal(publication_id, Uuid), source.id, source.mime_type,
                   source.size_bytes, source.private_image, func.coalesce(source.alt_text, "")).where(source.id == asset_id, *_previewable()),
        ).returning(parent.id)).one_or_none()
        if row is None:
            from components.editorial_drafts import DraftImageInvalid
            raise DraftImageInvalid("Одна из иллюстраций больше не доступна для публикации")


class MediaLibraryFull(ValueError):
    """Медиатека достигла общего лимита."""


def _item(row):
    return {"id": str(row.id), "name": row.original_name, "mime_type": row.mime_type, "size_bytes": row.size_bytes,
            "alt_text": row.alt_text, "is_public": row.is_public,
            "created_at": row.created_at.astimezone(timezone.utc).isoformat(),
            "rights_holder": row.rights_holder, "source_note": row.source_note,
            "metadata_version": row.metadata_version}


def _metadata():
    m = _MEDIA.c
    return (m.id, m.original_name, m.mime_type, m.size_bytes, m.alt_text, m.is_public, m.created_at, m.rights_holder, m.source_note, m.metadata_version)


def list_editor_media(session, *, before, query=""):
    """Только метаданные; вызывающий код отдельно проверяет допуск редактора."""
    m = _MEDIA.c
    q = select(*_metadata()).where(m.scope=="article_editor")
    if not isinstance(query, str) or len(query)>120 or "\0" in query:
        raise ValueError("Некорректный поиск")
    if query.strip():
        term = query.strip()
        q = q.where(or_(*(func.strpos(func.lower(func.coalesce(field, "")), term.lower()) > 0
                       for field in (m.original_name, m.alt_text, m.rights_holder, m.source_note))))
    if before is not None:
        q = q.where(tuple_(m.created_at, m.id) < tuple_(*parse_editor_cursor(before)))
    rows = session.execute(q.order_by(m.created_at.desc(), m.id.desc()).limit(_PAGE_SIZE + 1)).all()
    items = [_item(row) for row in rows[:_PAGE_SIZE]]
    next_before = None
    if len(rows) > _PAGE_SIZE:
        item = items[-1]
        next_before = item["created_at"] + "|" + item["id"]
    return {"items": items, "next_before": next_before}


def _previewable():
    m = _MEDIA.c
    return (m.scope=="article_editor", m.is_public.is_(False), m.private_image.is_not(None),
            m.mime_type.in_(tuple(_FORMATS)), m.size_bytes.between(1, MAX_IMAGE_BYTES))


def available_editor_images(session, asset_ids):
    """Проверяет только ID в общем закрытом каталоге редакторов, без чтения байтов."""
    if not asset_ids:
        return set()
    media_reference_guard(session)
    return set(session.scalars(select(_MEDIA.c.id).where(_MEDIA.c.id.in_(asset_ids), *_previewable())))


def read_editor_image(session, asset_id):
    """Только заново сохранённые приватные байты, без перехода к storage_key."""
    m = _MEDIA.c
    return session.execute(
        select(m.mime_type, m.private_image).where(m.id == asset_id, *_previewable())
    ).one_or_none()


def prepare_editor_image(raw, mime, filename):
    """Принимает только одно статическое PNG/JPEG, сохраняет заново без метаданных."""
    if mime not in _ALLOWED or not 1 <= len(raw) <= MAX_IMAGE_BYTES or len(filename) > 1600:
        raise ValueError("Недопустимый размер или формат изображения")
    name = normalize("NFC", unquote(filename, encoding="utf-8", errors="strict")).strip()
    if (not 1 <= len(name) <= 150 or name in {".", ".."} or any(c in "/\\" or category(c).startswith("C") for c in name)):
        raise ValueError("Некорректное имя изображения")
    if mime == "application/pdf":
        validate_pdf(raw)
        return name, "pdf", mime, bytes(raw)
    expected, extension = _FORMATS[mime]
    try:
        with Image.open(BytesIO(raw), formats=[expected]) as source:
            width, height = source.size
            if (not (1 <= width <= 4096 and 1 <= height <= 4096) or width * height > 4_000_000
                    or getattr(source, "n_frames", 1) != 1):
                raise ValueError("Изображение слишком большое или анимированное")
            source.load()
            oriented = ImageOps.exif_transpose(source)
            mode = "RGBA" if expected in ("PNG","WEBP") else "RGB"
            with Image.new(mode, oriented.size) as clean, BytesIO() as output:
                clean.paste(oriented.convert(mode))
                clean.save(output, format=expected, **({"lossless": True} if expected == "WEBP" else {}))
                data = output.getvalue()
    except (UnidentifiedImageError, OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError("Не удалось прочитать изображение") from exc
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError("Изображение превышает 4 МиБ после обработки")
    return name, extension, mime, data


def private_media_bytes(session):
    """Called under media_reference_guard: live bytes plus unexpired staging."""
    session.execute(text('DELETE FROM editor_article_imports WHERE expires_at <= now()'))
    session.execute(text('DELETE FROM editor_article_import_cancellations WHERE expires_at <= now()'))
    used = session.execute(select(func.coalesce(func.sum(_MEDIA.c.size_bytes), 0)).where(_MEDIA.c.scope=="article_editor",_MEDIA.c.private_image.is_not(None))).scalar_one()
    reserved = session.scalar(text('SELECT COALESCE(sum(normalized_bytes),0) FROM editor_article_import_images WHERE image_bytes IS NOT NULL'))
    return used + reserved


def store_editor_image(session, image):
    """Запись и общий лимит атомарны; авторизацию проверяет вызывающий код."""
    name, extension, mime, data = image
    m = _MEDIA.c
    # Общий ключ блокировки квоты для всех процессов Логоса в этой БД.
    media_reference_guard(session)
    used = private_media_bytes(session)
    if used + len(data) > MAX_LIBRARY_BYTES:
        raise MediaLibraryFull
    uid = uuid4()
    record = insert(_MEDIA).values(id=uid, storage_key=f"editor/private/{uid}", original_name=name,
                                  extension=extension, mime_type=mime, size_bytes=len(data),
                                  sha256=sha256(data).hexdigest(), is_public=False,
                                  private_image=data).returning(*_metadata())
    return _item(session.execute(record).one())


def media_reference_guard(session):
    """Serialize checked references, publication snapshots, upload and removal."""
    session.execute(select(func.pg_advisory_xact_lock(761005, 1)))


def validate_pdf(raw):
    """Limit structural PDF inspection; originals remain private downloads only."""
    if not raw.startswith(b"%PDF-") or not raw.rstrip().endswith(b"%%EOF"):
        raise ValueError("Некорректный PDF")
    try:
        reader = PdfReader(BytesIO(raw), strict=True, root_object_recovery_limit=100,
                           xref_stream_maximum_entries=20000)
        if reader.is_encrypted or not 1 <= len(reader.pages) <= 100:
            raise ValueError("PDF защищён или содержит слишком много страниц")
        # No document actions, forms, annotations or embedded files in admitted
        # scan documents. Walk reachable object dictionaries, not raw strings.
        forbidden = {"/AA", "/OpenAction", "/AcroForm", "/Annots", "/JavaScript", "/JS",
                     "/EmbeddedFiles", "/EF", "/Launch", "/RichMedia", "/Names", "/XFA"}
        pending = [reader.trailer["/Root"]]
        seen = set()
        count = 0
        while pending:
            obj = pending.pop()
            count += 1
            if count > 20000:
                raise ValueError("Слишком сложная структура PDF")
            if isinstance(obj, IndirectObject):
                key = (obj.idnum, obj.generation)
                if key in seen:
                    continue
                seen.add(key)
                obj = obj.get_object()
            if isinstance(obj, DictionaryObject):
                if forbidden.intersection(obj.keys()):
                    raise ValueError("Интерактивные PDF и вложения не поддерживаются")
                pending.extend(obj.values())
            elif isinstance(obj, ArrayObject):
                pending.extend(obj)
    except (PdfReadError, OSError, TypeError, RecursionError, KeyError) as exc:
        raise ValueError("Не удалось прочитать PDF") from exc


class MediaInUse(ValueError):
    pass


class MediaVersionConflict(ValueError):
    pass


def update_metadata(db, uid, payload):
    if set(payload) != {"expected_version", "alt_text", "rights_holder", "source_note"}:
        raise ValueError("Некорректные поля")
    values = {}
    for key in ("alt_text","rights_holder","source_note"):
        value = payload[key]
        limit = 300 if key == "alt_text" else 500
        if not isinstance(value, str) or len(value)>limit or "\0" in value:
            raise ValueError("Некорректные метаданные")
        values[key] = value.strip()
    if type(payload["expected_version"]) is not int:
        raise ValueError("Некорректная версия")
    m = _MEDIA.c
    row = db.execute(update(_MEDIA).where(m.id==uid, m.scope=="article_editor", m.private_image.is_not(None), m.is_public.is_(False),
        m.metadata_version==payload["expected_version"]).values(**values,metadata_version=m.metadata_version+1)
        .returning(*_metadata())).one_or_none()
    if row is None:
        raise MediaVersionConflict("Файл изменён или отсутствует")
    return _item(row)


def read_private_pdf(db, uid):
    m = _MEDIA.c
    return db.execute(select(m.private_image).where(m.id==uid,m.scope=="article_editor",m.mime_type=="application/pdf",
        m.is_public.is_(False),m.private_image.is_not(None))).scalar_one_or_none()


def media_usage(db, uid):
    if not db.scalar(select(_MEDIA.c.id).where(_MEDIA.c.id==uid,_MEDIA.c.scope=="article_editor")):
        # Unknown/private identities return the same neutral result; never scan private IDs.
        return {key:False for key in ("articles","draft_history","published_history","snapshots","category_covers","site_logo","page_blocks")}
    # Conservative check across live, draft, history, cover and CMS blocks.
    # A textual legacy reference prevents deletion too, rather than risking loss.
    rules = {
        "articles": "SELECT 1 FROM publications WHERE strpos(lower(content),:id)>0 OR strpos(lower(coalesce(extra_data::text,'')),:id)>0 OR CAST(draft_cover_asset_id AS text)=:id OR CAST(published_cover_asset_id AS text)=:id OR strpos(lower(coalesce(editorial_metadata::text,'')),:id)>0",
        "draft_history": "SELECT 1 FROM publication_draft_revisions WHERE strpos(lower(content),:id)>0 OR CAST(cover_asset_id AS text)=:id OR strpos(lower(coalesce(editorial_metadata::text,'')),:id)>0",
        "published_history": "SELECT 1 FROM publication_published_revisions WHERE strpos(lower(content),:id)>0 OR CAST(cover_asset_id AS text)=:id OR strpos(lower(coalesce(editorial_metadata::text,'')),:id)>0",
        "snapshots": "SELECT 1 FROM publication_image_snapshots WHERE CAST(source_asset_id AS text)=:id",
        "category_covers": "SELECT 1 FROM category_cover_snapshots WHERE CAST(source_asset_id AS text)=:id",
        "site_logo": "SELECT 1 FROM site_logo_snapshot WHERE CAST(source_asset_id AS text)=:id",
        "page_blocks": "SELECT 1 FROM page_blocks WHERE strpos(lower(settings::text),:id)>0",
    }
    return {key: bool(db.execute(text("SELECT EXISTS("+query+")"), {"id":str(uid)}).scalar())
            for key,query in rules.items()}


def delete_unused_media(db, uid, version):
    if type(version) is not int:
        raise ValueError("Некорректная версия")
    media_reference_guard(db)
    if any(media_usage(db, uid).values()):
        raise MediaInUse("Файл используется в материалах или исторических версиях")
    m = _MEDIA.c
    deleted = db.execute(delete(_MEDIA).where(m.id==uid,m.scope=="article_editor",m.private_image.is_not(None),m.is_public.is_(False),
        m.metadata_version==version).returning(m.id)).scalar_one_or_none()
    if deleted is None:
        raise MediaVersionConflict("Файл изменён или отсутствует")

CATEGORY_COVER = table("category_cover_snapshots", column("category_id", Uuid), column("id", Uuid),
                       column("source_asset_id", Uuid), column("mime_type"), column("image_bytes", LargeBinary),
                       column("size_bytes"), column("alt_text"))

def change_category_cover(db, category_id, payload):
    from components.editorial_categories import _lock, CategoryConflict
    from components.editorial_drafts import CATEGORY
    from uuid import UUID
    if set(payload) != {"expected_version", "asset_id", "confirm_public", "alt"} or type(payload["expected_version"]) is not int:
        raise ValueError("Некорректные поля обложки")
    if payload["confirm_public"] is not True:
        raise ValueError("Подтвердите публикацию изображения рубрики")
    alt = payload["alt"]
    if not isinstance(alt,str) or len(alt)>300 or "\0" in alt:
        raise ValueError("Некорректный альтернативный текст")
    _lock(db)
    category = db.execute(select(CATEGORY.c.category_version).where(CATEGORY.c.id==category_id).with_for_update()).scalar_one_or_none()
    if category is None:
        raise LookupError("Рубрика не найдена")
    if category != payload["expected_version"]:
        raise CategoryConflict("Рубрика изменена")
    media_reference_guard(db)
    image = None
    if payload["asset_id"] is not None:
        try:
            uid = UUID(payload["asset_id"])
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValueError("Некорректная обложка") from exc
        image = db.execute(select(_MEDIA.c.mime_type,_MEDIA.c.private_image,_MEDIA.c.size_bytes)
                  .where(_MEDIA.c.id==uid,*_previewable())).one_or_none()
        if image is None:
            raise ValueError("Изображение не найдено")
    db.execute(delete(CATEGORY_COVER).where(CATEGORY_COVER.c.category_id==category_id))
    if image is not None:
        db.execute(insert(CATEGORY_COVER).values(category_id=category_id,id=uuid4(),source_asset_id=uid,
                   mime_type=image.mime_type,image_bytes=image.private_image,size_bytes=image.size_bytes,alt_text=alt.strip()))
    db.execute(update(CATEGORY).where(CATEGORY.c.id==category_id).values(category_version=category+1))
    return {"category_version":category+1}
