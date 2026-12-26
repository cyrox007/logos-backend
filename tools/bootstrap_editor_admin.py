"""Explicit offline selection of the first administrator from existing grants."""
from argparse import ArgumentParser
from uuid import UUID
from components.auth.editor_admin import bootstrap_admin
from database import Database


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("uid", type=UUID)
    args = parser.parse_args()
    with Database.connect_database(editor=True) as db, db.begin():
        bootstrap_admin(db, args.uid)
    print("Первичный администратор назначен. Предыдущие сессии отозваны.")


if __name__ == "__main__":
    main()
