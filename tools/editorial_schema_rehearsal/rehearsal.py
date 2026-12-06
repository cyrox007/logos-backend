"""Run the draft migration against a new, disposable local PostgreSQL cluster."""

import argparse
import os
from pathlib import Path
import secrets
import socket
import subprocess
import tempfile
import sys
from uuid import UUID

from alembic import command
from alembic.config import Config
import sqlalchemy as sa

from import_rehearsal import exercise_import
from http_rehearsal import exercise_http
from media_rehearsal import exercise_media


def run(pg_bin: Path) -> None:
    # No DSN, ambient database credentials or existing data directory are used.
    with tempfile.TemporaryDirectory(prefix="logos-editorial-") as work:
        work = Path(work)
        data = work / "pgdata"
        password = secrets.token_hex(32)
        password_file = work / "init-password"
        password_file.write_text(password + "\n", encoding="utf-8")
        password_file.chmod(0o600)
        subprocess.run([
            str(pg_bin / "initdb"), "-D", str(data), "--username=logos_rehearsal",
            "--auth=scram-sha-256", "--encoding=UTF8", "--no-locale",
            "--pwfile", str(password_file),
        ], check=True, capture_output=True)
        password_file.unlink()
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]

        pg_ctl = str(pg_bin / "pg_ctl")
        subprocess.run([
            pg_ctl, "-D", str(data), "-l", str(work / "postgres.log"),
            "-o", f"-h 127.0.0.1 -p {port} -c unix_socket_directories=''",
            "-w", "-t", "20", "start",
        ], check=True, capture_output=True)
        try:
            engine = sa.create_engine(sa.URL.create(
                "postgresql+psycopg2", username="logos_rehearsal", password=password,
                host="127.0.0.1", port=port, database="postgres",
            ))
            try:
                exercise(engine)
                exercise_http(engine, empty=True)
                exercise_import(engine)
                exercise_http(engine)
                exercise_media(engine, work)
                exercise_main_chain(engine, port, password)
            finally:
                engine.dispose()
        finally:
            subprocess.run([pg_ctl, "-D", str(data), "-m", "fast", "-w", "stop"],
                           check=True, capture_output=True)


def exercise_main_chain(engine: sa.Engine, port: int, password: str) -> None:
    """Run the actual application CLI in a second database of this ephemeral cluster."""
    name = "logos_release_test"
    root = Path(__file__).resolve().parents[2]
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.exec_driver_sql("CREATE DATABASE logos_release_test")
    target = sa.create_engine(engine.url.set(database=name))
    env = {
        "PATH": os.environ.get("PATH", ""),
        "SERVER_HTTP_PROTOCOL": "http://", "SERVER_ADDR": "127.0.0.1", "SERVER_PORT": "8090",
        "FRONTEND_HTTP_PROTOCOL": "http://", "FRONTEND_ADDR": "127.0.0.1", "FRONTEND_PORT": "8080",
        "DB_HOST": "127.0.0.1", "DB_PORT": str(port), "DB_NAME": name,
        "DB_USER": "logos_rehearsal", "DB_PASSWORD": password,
    }
    legacy = "68ffbac98f22"
    head = "logos_0001_editorial"
    legacy_tables = {"users", "devices", "alembic_version"}
    editorial_tables = {"categories", "publications", "pages", "page_blocks", "media_assets"}
    def migrate(action: str, revision: str) -> None:
        result = subprocess.run([sys.executable, "-m", "alembic", "-c", "alembic.ini", action, revision],
                                cwd=root, env=env, capture_output=True, timeout=30)
        if result.returncode:
            raise RuntimeError(f"Application migration {action} {revision} failed (status {result.returncode})")
    def check(version: str, tables: set[str]) -> None:
        with target.connect() as conn:
            assert conn.scalar(sa.text("select current_database()")) == name
            assert conn.scalar(sa.text("select version_num from alembic_version")) == version
            assert set(sa.inspect(conn).get_table_names()) == tables
    try:
        # A first launch starts clean and needs only the application's regular migration command.
        migrate("upgrade", "head")
        check(head, legacy_tables | editorial_tables)
        exercise_http(target, empty=True)
        migrate("downgrade", legacy)
        check(legacy, legacy_tables)
        # A pre-existing account/device in Logos must survive upgrade and rollback.
        with target.begin() as conn:
            conn.execute(sa.text("""
                INSERT INTO users (id,uid,phone,email,password,firstname,surname,patronymic,
                                    monc,holy_orders,role,user_image,status,register_date,is_deleted)
                VALUES (1,'00000000-0000-4000-8000-000000000001','fixture','fixture@example.test','unused-test',
                        'Ada','Example','',false,false,1,'','fixture',now(),false)
            """))
            conn.execute(sa.text("INSERT INTO devices VALUES (1,1,'unused-test','127.0.0.1','fixture')"))
            before = conn.execute(sa.text("SELECT row_to_json(users), row_to_json(devices) FROM users JOIN devices ON user_id=users.id")).all()
        for action, version, tables in [
            ("upgrade", "head", legacy_tables | editorial_tables),
            ("upgrade", "head", legacy_tables | editorial_tables),
            ("downgrade", legacy, legacy_tables),
            ("upgrade", "head", legacy_tables | editorial_tables),
        ]:
            migrate(action, version)
            check(head if version == "head" else legacy, tables)
            with target.connect() as conn:
                assert conn.execute(sa.text("SELECT row_to_json(users), row_to_json(devices) FROM users JOIN devices ON user_id=users.id")).all() == before
    finally:
        target.dispose()
    print("PASS application Alembic: clean head, empty API, existing accounts preserved, repeat and downgrade/re-upgrade")


def exercise(engine: sa.Engine) -> None:
    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).resolve().parent))
    domain = {"categories", "publications", "pages", "page_blocks", "media_assets"}
    ids = {f"u{i}": UUID(int=i) for i in range(1, 9)}

    def scalar(conn, query):
        return conn.scalar(sa.text(query))

    def sql(conn, query):
        return conn.execute(sa.text(query), ids)

    def reject(conn, query, wanted):
        try:
            with conn.begin_nested():
                sql(conn, query)
        except sa.exc.IntegrityError as error:
            assert error.orig.pgcode == wanted, error
        else:
            raise AssertionError(query)

    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        assert scalar(conn, "select current_database()") == "postgres"
        assert not sa.inspect(conn).get_table_names()
        print("PostgreSQL", scalar(conn, "show server_version"))
        sql(conn, "CREATE TABLE unrelated_marker (id integer PRIMARY KEY)")
        sql(conn, "INSERT INTO unrelated_marker VALUES (42)")
        command.upgrade(cfg, "head")
        command.upgrade(cfg, "head")
        assert set(sa.inspect(conn).get_table_names()) == domain | {"unrelated_marker", "alembic_version"}
        assert scalar(conn, "select version_num from alembic_version") == "logos_0001_editorial"
        sql(conn, "INSERT INTO categories(id,slug,title) VALUES (:u1,'lectures','Лекции')")
        sql(conn, "INSERT INTO categories(id,slug,title,parent_id) VALUES (:u2,'texts','Тексты',:u1)")
        sql(conn, """INSERT INTO publications(id,slug,title,content,source_type,extra_data,category_id)
            VALUES (:u3,'sample','Тест','Материал','lecture',
            jsonb_build_object('schema','logos.lecture','version',1),:u2)""")
        sql(conn, "INSERT INTO pages(id,slug,title) VALUES (:u4,'about','О проекте')")
        sql(conn, "INSERT INTO page_blocks(id,page_id,block_type,settings) VALUES (:u5,:u4,'text',jsonb_build_object('visible',true))")
        sql(conn, """INSERT INTO media_assets(id,storage_key,original_name,extension,mime_type,size_bytes,sha256)
            VALUES (:u6,'sample.png','sample.png','png','image/png',20,repeat('a',64))""")
        assert scalar(conn, "select extra_data->>'schema' from publications") == "logos.lecture"
        assert scalar(conn, "select settings->>'visible' from page_blocks") == "true"
        for table, column in (("pages","is_published"),("publications","is_published"),("media_assets","is_public")):
            assert scalar(conn, f"select {column} from {table}") is False
        reject(conn, "INSERT INTO categories(id,slug,title) VALUES (:u8,'lectures','duplicate')", "23505")
        reject(conn, "INSERT INTO page_blocks(id,page_id,block_type) VALUES (:u8,:u7,'text')", "23503")
        reject(conn, "UPDATE media_assets SET size_bytes = -1", "23514")
        reject(conn, "UPDATE media_assets SET sha256 = 'bad'", "23514")
        assert scalar(conn, "select count(*) from page_blocks") == 1
        command.downgrade(cfg, "base")
        assert set(sa.inspect(conn).get_table_names()) == {"unrelated_marker", "alembic_version"}
        assert scalar(conn, "select count(*) from alembic_version") == 0
        assert scalar(conn, "select id from unrelated_marker") == 42
        command.upgrade(cfg, "head")
        assert set(sa.inspect(conn).get_table_names()) == domain | {"unrelated_marker", "alembic_version"}
        assert all(scalar(conn, f"select count(*) from {t}") == 0 for t in domain)
    print("PASS: upgrade twice, UUID/JSONB, private defaults, constraints, downgrade isolation and re-upgrade")



if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", required=True, type=Path,
                        help="PostgreSQL bin directory containing initdb and pg_ctl")
    run(parser.parse_args().pg_bin.resolve(strict=True))
