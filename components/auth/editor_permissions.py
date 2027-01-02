"""Editorial permissions independent of legacy user roles; checked in the transaction."""
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import text

from components.auth.editor_sessions import resolve_editor, resolve_editor_idle, renew_editor_idle, EditorAccessDenied


class EditorPermissionDenied(PermissionError):
    """Authenticated user does not have the requested permission."""


_FULL = frozenset(("read", "write", "create", "publish", "category", "media_read", "media_write"))
PERMISSIONS = {
    "admin": _FULL | {"users", "audit", "review"},
    "chief": _FULL | {"review"},
    "editor": _FULL,  # Existing grants retain the complete existing workflow.
    "author": frozenset(("read", "write", "create")),
    "corrector": frozenset(("read", "write", "media_read")),
}


@dataclass(frozen=True)
class CapabilityContext:
    uid: UUID
    role: str

    @property
    def own_only(self):
        return self.role == "author"

    @property
    def permissions(self):
        return sorted(PERMISSIONS[self.role])


def require_editor_permission(session, token, action=None, publication_id=None):
    uid = resolve_editor(session, token)
    # Serialize role/password/block management with authorized writes. Recheck
    # after acquiring the grant: a previous session may have been revoked.
    role = session.scalar(text(
        "SELECT editor_role FROM editor_grants WHERE user_uid=:uid AND NOT blocked FOR UPDATE"
    ), {"uid": uid})
    if role not in PERMISSIONS:
        raise EditorAccessDenied("Нет действующей редакционной сессии")
    current_uid, idle_due = resolve_editor_idle(session, token)
    if current_uid != uid:
        raise EditorAccessDenied("Нет действующей редакционной сессии")
    if action is not None and action not in PERMISSIONS[role]:
        raise EditorPermissionDenied("Недостаточно редакционных полномочий")
    if role == "author" and publication_id is not None:
        # Owner is set on creation, never inferred from an arbitrary legacy role
        # or a later editor's revision. No foreign or ownerless drafts.
        owner = session.scalar(text(
            "SELECT owner_uid FROM publications WHERE id=:id"
        ), {"id": publication_id})
        if owner != uid:
            from components.editorial_drafts import DraftNotFound
            raise DraftNotFound("Материал не найден")
    if idle_due:
        renew_editor_idle(session, token, uid)
    return CapabilityContext(uid, role)
