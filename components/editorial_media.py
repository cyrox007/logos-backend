"""Метаданные медиатеки; файлы и хранение не являются частью этого контракта."""

from datetime import timezone

from sqlalchemy import DateTime, Uuid, column, select, table, tuple_

from components.editorial_drafts import parse_editor_cursor

_PAGE_SIZE = 20
_MEDIA = table(
    "media_assets", column("id", Uuid), column("original_name"), column("mime_type"),
    column("size_bytes"), column("alt_text"), column("is_public"),
    column("created_at", DateTime(timezone=True)),
)


def list_editor_media(session, *, before):
    """Только метаданные; вызывающий код отдельно проверяет допуск редактора."""
    m = _MEDIA.c
    q = select(m.id, m.original_name, m.mime_type, m.size_bytes, m.alt_text, m.is_public, m.created_at)
    if before is not None:
        q = q.where(tuple_(m.created_at, m.id) < tuple_(*parse_editor_cursor(before)))
    rows = session.execute(q.order_by(m.created_at.desc(), m.id.desc()).limit(_PAGE_SIZE + 1)).all()
    items = [
        {"id": str(row.id), "name": row.original_name, "mime_type": row.mime_type, "size_bytes": row.size_bytes,
         "alt_text": row.alt_text, "is_public": row.is_public,
         "created_at": row.created_at.astimezone(timezone.utc).isoformat()}
        for row in rows[:_PAGE_SIZE]
    ]
    next_before = None
    if len(rows) > _PAGE_SIZE:
        item = items[-1]
        next_before = item["created_at"] + "|" + item["id"]
    return {"items": items, "next_before": next_before}
