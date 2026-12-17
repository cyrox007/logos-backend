"""Однократная настройка отдельного пароля существующего редактора."""
from argparse import ArgumentParser
from getpass import getpass
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError

from components.auth.editor_sessions import EditorAccessDenied, set_editor_password
from database import Database


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("editor_uid", type=UUID)
    parser.add_argument("login")
    args = parser.parse_args()
    password = getpass("Пароль редактора: ")
    if password != getpass("Повторите пароль: "):
        parser.exit(1, "Пароли не совпадают.\n")
    try:
        with Database.connect_database(editor=True) as db, db.begin():
            set_editor_password(db, args.editor_uid, args.login, password)
    except (EditorAccessDenied, ValueError) as exc:
        parser.exit(1, f"{exc}\n")
    except SQLAlchemyError:
        parser.exit(1, "Не удалось сохранить учётные данные редактора.\n")
    print("Логин и пароль сохранены. Старые сессии редактора завершены.")


if __name__ == "__main__":
    main()
