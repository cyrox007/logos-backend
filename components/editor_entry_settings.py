"""Private authoritative routing configuration, never part of site_settings."""
from sqlalchemy import text
from components.editor_entry import validate_editor_entry
from components.auth.editor_permissions import require_editor_permission, EditorPermissionDenied
from components.auth.editor_admin import _audit


class EntryUnavailable(RuntimeError):
    pass


class EntryConflict(ValueError):
    pass


def current_entry(db, *, static_url):
    row = db.execute(text('SELECT path, version FROM editor_entry_settings WHERE id=1')).one_or_none()
    if row is None or row.path is None or row.version < 1:
        raise EntryUnavailable('Редакционный адрес не настроен')
    try:
        path = validate_editor_entry(row.path, static_url=static_url)
    except ValueError:
        raise EntryUnavailable('Редакционный адрес недоступен') from None
    return {'enabled': True, 'path': path, 'version': row.version}


def read_entry(db, token, *, dynamic, configured_path, static_url):
    require_editor_permission(db, token, 'users')
    if not dynamic:
        return {'enabled': False, 'path': configured_path, 'version': None}
    return current_entry(db, static_url=static_url)


def _change(db, actor, path, expected, *, static_url, action):
    path = validate_editor_entry(path, static_url=static_url)
    if type(expected) is not int or expected < 1:
        raise ValueError('Некорректная версия редакционного адреса')
    row = db.execute(text('SELECT path, version FROM editor_entry_settings WHERE id=1 FOR UPDATE')).one_or_none()
    if row is None or row.version != expected or row.path is None:
        raise EntryConflict('Адрес изменился. Обновите настройки.')
    # A recovery may deliberately fix a damaged value. Never read or log it.
    if row.path == path:
        return current_entry(db, static_url=static_url)
    version = db.scalar(text('UPDATE editor_entry_settings SET path=:path, version=version+1, updated_at=statement_timestamp() '
                             'WHERE id=1 AND version=:expected RETURNING version'), {'path':path,'expected':expected})
    if version is None:
        raise EntryConflict('Адрес изменился. Обновите настройки.')
    _audit(db, actor, actor, action)
    return {'enabled':True, 'path':path, 'version':version}


def write_entry(db, token, payload, *, dynamic, static_url):
    actor = require_editor_permission(db, token, 'users').uid
    if not dynamic:
        raise EntryConflict('Изменение адреса требует однократной настройки сервера')
    if (not isinstance(payload, dict) or set(payload) != {'path','expected_version','confirm'}
            or payload['confirm'] is not True or not isinstance(payload['path'],str)):
        raise ValueError('Подтвердите изменение редакционного адреса')
    return _change(db, actor, payload['path'], payload['expected_version'], static_url=static_url, action='entry:change')


def initialize_entry(db, path, *, static_url):
    """Offline operator only, seed the already working environment value exactly once."""
    path = validate_editor_entry(path, static_url=static_url)
    version = db.scalar(text('UPDATE editor_entry_settings SET path=:path, version=1, updated_at=statement_timestamp() '
                             'WHERE id=1 AND version=0 AND path IS NULL RETURNING version'), {'path':path})
    if version is None:
        raise EntryConflict('Редакционный адрес уже инициализирован')
    return version


def recover_entry(db, actor, path, expected, *, static_url):
    """Explicit offline operator recovery; no session changes or prior-path fallback."""
    uid = db.scalar(text("SELECT g.user_uid FROM editor_grants g JOIN users u ON g.user_uid=u.uid "
                         "WHERE g.user_uid=:actor AND g.editor_role='admin' AND NOT g.blocked AND NOT u.is_deleted FOR UPDATE OF g"), {'actor':actor})
    if uid is None:
        raise EditorPermissionDenied('Требуется действующий администратор')
    return _change(db, actor, path, expected, static_url=static_url, action='entry:recover')
