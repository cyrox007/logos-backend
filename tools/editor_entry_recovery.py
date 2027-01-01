"""Offline, explicitly configured editor-entry seed / recovery; no path printed."""
from argparse import ArgumentParser
import os
from uuid import UUID
from sqlalchemy.exc import SQLAlchemyError
from components.auth.editor_permissions import EditorPermissionDenied
from components.editor_entry_settings import initialize_entry, recover_entry, EntryConflict, EntryUnavailable
from database import Database
from settings import config


def main():
    parser = ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='operation', required=True)
    sub.add_parser('initialize')
    recover = sub.add_parser('recover')
    recover.add_argument('admin_uid', type=UUID)
    recover.add_argument('expected_version', type=int)
    args = parser.parse_args()
    if not os.environ.get('LOGOS_EDITOR_PATH'):
        parser.exit(1,'Необходим явно заданный LOGOS_EDITOR_PATH.\n')
    try:
        with Database.connect_database(editor=True) as db, db.begin():
            if args.operation == 'initialize':
                version = initialize_entry(db, config.EDITOR_PATH, static_url=config.STATICS_URLPATH)
            else:
                version = recover_entry(db, args.admin_uid, config.EDITOR_PATH, args.expected_version, static_url=config.STATICS_URLPATH)['version']
    except (SQLAlchemyError, EntryConflict, EntryUnavailable, EditorPermissionDenied, ValueError):
        parser.exit(1,'Не удалось сохранить редакционный адрес. Проверьте конфигурацию, версию и допуск.\n')
    print(f'Редакционный адрес сохранён. Версия: {version}.')


if __name__ == '__main__':
    main()
