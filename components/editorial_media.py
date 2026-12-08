"""Закрытые изображения и метаданные медиатеки редактора."""

from datetime import timezone
from hashlib import sha256
from io import BytesIO
from unicodedata import category, normalize
from urllib.parse import unquote
from uuid import uuid4

from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy import DateTime, LargeBinary, Uuid, column, func, insert, literal, select, table, tuple_

from components.editorial_drafts import parse_editor_cursor

MAX_IMAGE_BYTES = 4 * 1024 * 1024
MAX_LIBRARY_BYTES = 64 * 1024 * 1024
_FORMATS = {"image/png": ("PNG", "png"), "image/jpeg": ("JPEG", "jpg")}
_PAGE_SIZE = 20
_MEDIA = table(
    "media_assets", column("id", Uuid), column("original_name"), column("mime_type"),
    column("size_bytes"), column("alt_text"), column("is_public"),
    column("created_at", DateTime(timezone=True)), column("extension"), column("storage_key"),
    column("sha256"), column("private_image", LargeBinary),
)


PUBLIC_IMAGE = table(
    "publication_image_snapshots", column("id", Uuid), column("publication_id", Uuid),
    column("source_asset_id", Uuid), column("mime_type"), column("size_bytes"),
    column("image_bytes", LargeBinary),
)


def snapshot_editor_images(session, publication_id, asset_ids):
    """Копии относятся только к текущей одноразовой публикации; без коммита."""
    parent = PUBLIC_IMAGE.c
    source = _MEDIA.c
    for asset_id in sorted(asset_ids):
        row = session.execute(insert(PUBLIC_IMAGE).from_select(
            [parent.id, parent.publication_id, parent.source_asset_id, parent.mime_type,
             parent.size_bytes, parent.image_bytes],
            select(literal(uuid4(), Uuid), literal(publication_id, Uuid), source.id, source.mime_type,
                   source.size_bytes, source.private_image).where(source.id == asset_id, *_previewable()),
        ).returning(parent.id)).one_or_none()
        if row is None:
            from components.editorial_drafts import DraftImageInvalid
            raise DraftImageInvalid("Одна из иллюстраций больше не доступна для публикации")


class MediaLibraryFull(ValueError):
    """Медиатека достигла общего лимита."""


def _item(row):
    return {"id": str(row.id), "name": row.original_name, "mime_type": row.mime_type, "size_bytes": row.size_bytes,
            "alt_text": row.alt_text, "is_public": row.is_public,
            "created_at": row.created_at.astimezone(timezone.utc).isoformat()}


def _metadata():
    m = _MEDIA.c
    return (m.id, m.original_name, m.mime_type, m.size_bytes, m.alt_text, m.is_public, m.created_at)


def list_editor_media(session, *, before):
    """Только метаданные; вызывающий код отдельно проверяет допуск редактора."""
    m = _MEDIA.c
    q = select(*_metadata())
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
    return (m.is_public.is_(False), m.private_image.is_not(None),
            m.mime_type.in_(tuple(_FORMATS)), m.size_bytes.between(1, MAX_IMAGE_BYTES))


def available_editor_images(session, asset_ids):
    """Проверяет только ID в общем закрытом каталоге редакторов, без чтения байтов."""
    if not asset_ids:
        return set()
    return set(session.scalars(select(_MEDIA.c.id).where(_MEDIA.c.id.in_(asset_ids), *_previewable())))


def read_editor_image(session, asset_id):
    """Только заново сохранённые приватные байты, без перехода к storage_key."""
    m = _MEDIA.c
    return session.execute(
        select(m.mime_type, m.private_image).where(m.id == asset_id, *_previewable())
    ).one_or_none()


def prepare_editor_image(raw, mime, filename):
    """Принимает только одно статическое PNG/JPEG, сохраняет заново без метаданных."""
    if mime not in _FORMATS or not 1 <= len(raw) <= MAX_IMAGE_BYTES or len(filename) > 1600:
        raise ValueError("Недопустимый размер или формат изображения")
    name = normalize("NFC", unquote(filename, encoding="utf-8", errors="strict")).strip()
    if (not 1 <= len(name) <= 150 or name in {".", ".."} or any(c in "/\\" or category(c).startswith("C") for c in name)):
        raise ValueError("Некорректное имя изображения")
    expected, extension = _FORMATS[mime]
    try:
        with Image.open(BytesIO(raw), formats=[expected]) as source:
            width, height = source.size
            if (not (1 <= width <= 4096 and 1 <= height <= 4096) or width * height > 4_000_000
                    or getattr(source, "n_frames", 1) != 1):
                raise ValueError("Изображение слишком большое или анимированное")
            source.load()
            oriented = ImageOps.exif_transpose(source)
            mode = "RGBA" if expected == "PNG" else "RGB"
            with Image.new(mode, oriented.size) as clean, BytesIO() as output:
                clean.paste(oriented.convert(mode))
                clean.save(output, format=expected)
                data = output.getvalue()
    except (UnidentifiedImageError, OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError("Не удалось прочитать изображение") from exc
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError("Изображение превышает 4 МиБ после обработки")
    return name, extension, mime, data


def store_editor_image(session, image):
    """Запись и общий лимит атомарны; авторизацию проверяет вызывающий код."""
    name, extension, mime, data = image
    m = _MEDIA.c
    # Общий ключ блокировки квоты для всех процессов Логоса в этой БД.
    session.execute(select(func.pg_advisory_xact_lock(761005, 1)))
    used = session.execute(select(func.coalesce(func.sum(m.size_bytes), 0)).where(m.private_image.is_not(None))).scalar_one()
    if used + len(data) > MAX_LIBRARY_BYTES:
        raise MediaLibraryFull
    uid = uuid4()
    record = insert(_MEDIA).values(id=uid, storage_key=f"editor/private/{uid}", original_name=name,
                                  extension=extension, mime_type=mime, size_bytes=len(data),
                                  sha256=sha256(data).hexdigest(), is_public=False,
                                  private_image=data).returning(*_metadata())
    return _item(session.execute(record).one())
