"""Administrative operations for explicitly granted editorial users."""
from uuid import UUID, uuid4

from sqlalchemy import text

from components.auth.editor_permissions import PERMISSIONS, EditorPermissionDenied, require_editor_permission
from components.auth.editor_sessions import set_editor_password


def _audit(db, actor, target, action):
    db.execute(text("INSERT INTO editor_admin_audit(actor_uid,target_uid,action) VALUES(:a,:t,:op)"),
               {"a": actor, "t": target, "op": action})


def _revoke(db, uid):
    db.execute(text("UPDATE editor_sessions SET revoked_at=statement_timestamp() "
                    "WHERE user_uid=:uid AND revoked_at IS NULL"), {"uid": uid})


def bootstrap_admin(db, uid):
    # Explicit offline operator choice of an existing, granted account.
    db.execute(text("LOCK TABLE editor_grants IN SHARE ROW EXCLUSIVE MODE"))
    if db.scalar(text("SELECT count(*) FROM editor_grants WHERE editor_role='admin'")):
        raise ValueError("Первичный администратор уже назначен")
    result = db.scalar(text("""UPDATE editor_grants SET editor_role='admin'
        WHERE user_uid=:uid AND NOT blocked AND EXISTS
        (SELECT 1 FROM users WHERE uid=:uid AND NOT is_deleted) RETURNING user_uid"""), {"uid": uid})
    if result is None:
        raise ValueError("Требуется действующий редакционный допуск")
    _revoke(db, uid)
    _audit(db, uid, uid, "bootstrap")


def _role(value):
    if not isinstance(value, str) or value not in PERMISSIONS or value == "admin":
        raise ValueError("Доступна роль сотрудника редакции")
    return value


def _target(db, uid):
    result = db.execute(text("""SELECT g.editor_role,g.blocked FROM editor_grants g JOIN users u ON u.uid=g.user_uid
        WHERE g.user_uid=:uid AND NOT u.is_deleted FOR UPDATE OF g"""), {"uid": uid}).one_or_none()
    if not result:
        raise LookupError("Редакционный пользователь не найден")
    if result.editor_role == "admin":
        raise EditorPermissionDenied("Администраторы изменяются только оператором")
    return result


def list_users(db, token, before=None):
    require_editor_permission(db, token, "users")
    rows = db.execute(text("""SELECT g.user_uid,g.editor_role,g.blocked,g.login_name,u.firstname,u.surname
        FROM editor_grants g JOIN users u ON u.uid=g.user_uid WHERE NOT u.is_deleted
        AND (CAST(:cursor AS uuid) IS NULL OR g.user_uid > CAST(:cursor AS uuid)) ORDER BY g.user_uid LIMIT 101"""),
        {"cursor": str(before) if before else None}).mappings().all()
    items = [dict(uid=str(row["user_uid"]), role=row["editor_role"], blocked=row["blocked"],
                  login=row["login_name"], name=" ".join(filter(None, (row["firstname"], row["surname"]))))
             for row in rows[:100]]
    return {"items": items, "next": items[-1]["uid"] if len(rows)>100 else None}


def create_user(db, token, payload):
    actor = require_editor_permission(db, token, "users").uid
    role = _role(payload["role"])
    uid = UUID(payload["existing_uid"]) if payload.get("existing_uid") else uuid4()
    if payload.get("existing_uid"):
        if not db.scalar(text("SELECT uid FROM users WHERE uid=:uid AND NOT is_deleted"), {"uid": uid}):
            raise LookupError("Пользователь не найден")
    else:
        name = payload.get("name")
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 100:
            raise ValueError("Укажите имя сотрудника")
        # No invented personal phone/email or usable legacy password. Technical,
        # unique identifiers satisfy old schema, excluded from legacy login.
        db.execute(text("""INSERT INTO users(uid,phone,email,password,firstname,surname,patronymic,
            monc,holy_orders,role,user_image,status,register_date,is_deleted,editor_only)
            VALUES(:uid,:phone,:email,'!',:name,'','',false,false,999,'default','offline',now(),false,true)"""),
            {"uid": uid, "phone": f"editor:{uid}", "email": f"{uid}@editor.invalid", "name": name.strip()})
    db.execute(text("INSERT INTO editor_grants(user_uid,editor_role) VALUES(:uid,:role)"), {"uid": uid, "role": role})
    set_editor_password(db, uid, payload["login"], payload["password"])
    _audit(db, actor, uid, "create:" + role)
    return {"uid": str(uid)}


def change_user(db, token, uid, payload):
    actor = require_editor_permission(db, token, "users").uid
    current = _target(db, uid)
    action = payload["action"]
    if action == "role":
        role = _role(payload["role"])
        db.execute(text("UPDATE editor_grants SET editor_role=:role WHERE user_uid=:uid"),
                   {"role": role, "uid": uid})
        _revoke(db, uid)
        _audit(db, actor, uid, "role:" + role)
    elif action == "block":
        blocked = payload["blocked"]
        if type(blocked) is not bool:
            raise ValueError("Некорректное состояние")
        db.execute(text("UPDATE editor_grants SET blocked=:blocked WHERE user_uid=:uid"),
                   {"blocked": blocked, "uid": uid})
        _revoke(db, uid)
        _audit(db, actor, uid, "block" if blocked else "unblock")
    elif action == "password":
        if current.blocked:
            raise ValueError("Разблокируйте пользователя до установки пароля")
        if not all(isinstance(payload[key], str) for key in ("login", "password")):
            raise ValueError("Некорректные данные")
        set_editor_password(db, uid, payload["login"], payload["password"])
        # Reset old operator key too; prior QR approvals refer to revoked sessions.
        db.execute(text("UPDATE editor_grants SET access_key_digest=NULL WHERE user_uid=:uid"), {"uid": uid})
        _audit(db, actor, uid, "password")
    elif action == "name":
        name = payload["name"]
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 100:
            raise ValueError("Укажите имя сотрудника")
        # Avoid silently rewriting legacy profile data.
        if not db.scalar(text("SELECT editor_only FROM users WHERE uid=:uid"), {"uid": uid}):
            raise ValueError("Имя существующего пользователя меняется в его профиле")
        db.execute(text("UPDATE users SET firstname=:name WHERE uid=:uid"), {"name": name.strip(), "uid": uid})
        _audit(db, actor, uid, "name")
    elif action == "revoke":
        _revoke(db, uid)
        _audit(db, actor, uid, "revoke")
    else:
        raise ValueError("Неизвестная операция")
    return {"uid": str(uid)}


def list_sessions(db, token, uid):
    require_editor_permission(db, token, "users")
    rows = db.execute(text("""SELECT session_uid,created_at,least(expires_at,coalesce(idle_expires_at,expires_at)) AS expires_at FROM editor_sessions
        WHERE user_uid=:uid AND revoked_at IS NULL AND expires_at>statement_timestamp()
        AND (idle_expires_at IS NULL OR idle_expires_at>statement_timestamp())
        ORDER BY created_at DESC LIMIT 100"""), {"uid": uid}).mappings().all()
    return {"items": [{"id": str(row["session_uid"]), "created_at": row["created_at"].isoformat(),
                        "expires_at": row["expires_at"].isoformat()} for row in rows]}


def revoke_session(db, token, uid, session_uid):
    actor = require_editor_permission(db, token, "users").uid
    _target(db, uid)
    changed = db.scalar(text("""UPDATE editor_sessions SET revoked_at=statement_timestamp()
        WHERE user_uid=:uid AND session_uid=:sid AND revoked_at IS NULL RETURNING session_uid"""),
        {"uid": uid, "sid": session_uid})
    if changed is None:
        raise LookupError("Сессия не найдена")
    _audit(db, actor, uid, "revoke_session")
    return {"uid": str(uid)}


def list_audit(db, token, before=None):
    require_editor_permission(db, token, "audit")
    rows = db.execute(text("""SELECT id,actor_uid,target_uid,action,created_at FROM editor_admin_audit
        WHERE (CAST(:before AS bigint) IS NULL OR id < CAST(:before AS bigint)) ORDER BY id DESC LIMIT 101"""),
        {"before": before}).mappings().all()
    items = [{**dict(row), "actor_uid": str(row["actor_uid"]), "target_uid": str(row["target_uid"]),
              "created_at": row["created_at"].isoformat()} for row in rows[:100]]
    return {"items": items, "next": items[-1]["id"] if len(rows)>100 else None}
