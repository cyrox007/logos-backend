"""Rehearse backup and forward update exclusively on fresh synthetic databases."""
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import tarfile
import tempfile
import time
from unittest import TestCase
from urllib.error import HTTPError, URLError
from urllib.request import build_opener, HTTPSHandler, ProxyHandler, Request
from uuid import UUID, uuid4

from PIL import Image
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session

ROOT = Path(__file__).resolve().parents[1]


class BackupRestore(TestCase):
    def test_isolated_restore_preserves_history_images_and_newer_source(self):
        env = os.environ.copy()
        self.assertEqual(env.get("LOGOS_BACKUP_REHEARSAL"), "1")
        self.assertEqual(env.get("DB_HOST"), "127.0.0.1")
        self.assertEqual(env.get("DB_NAME"), "logos_editor_test")
        self.assertTrue(env.get("DB_USER") and env.get("DB_PASSWORD"))
        self.assertTrue(1024 <= int(env["DB_PORT"]) <= 65535)
        suffix = uuid4().hex[:12]
        names = [f"logos_backup_{side}_{suffix}_test" for side in ("src", "dst")]
        user = uuid4()

        def engine(name):
            return create_engine(URL.create("postgresql", username=env["DB_USER"],
                password=env["DB_PASSWORD"], host=env["DB_HOST"], port=int(env["DB_PORT"]),
                database=name))

        control = engine(env["DB_NAME"])
        self.addCleanup(control.dispose)
        with control.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            for name in names:
                conn.execute(text(f'CREATE DATABASE "{name}"'))
                self.addCleanup(self.drop, control, name)
        source, restored = map(engine, names)
        self.addCleanup(source.dispose)
        self.addCleanup(restored.dispose)

        def migrate(name, revision):
            subprocess.run([sys.executable, "-m", "alembic", "upgrade", revision],
                           cwd=ROOT, env={**env, "DB_NAME": name}, check=True)

        # Create data at an actual earlier migration, then exercise the forward path.
        migrate(names[0], "logos_0006_public_images")
        historical = uuid4()
        with source.begin() as conn:
            conn.execute(text("""
                INSERT INTO users(uid,phone,email,password,firstname,surname,patronymic,monc,holy_orders,
                                  role,user_image,status,register_date,is_deleted)
                VALUES(:uid,:phone,:email,'fixture-only','Тест','Редактор','Тест',false,false,
                       999,'fixture','offline',now(),false)
            """), {"uid": user, "phone": str(user), "email": f"{user}@example.test"})
            conn.execute(text("INSERT INTO editor_grants(user_uid) VALUES(:uid)"), {"uid": user})
            conn.execute(text("""
                INSERT INTO publications(id,slug,title,content,source_type,is_published,published_at)
                VALUES(:id,'historical-fixture','Старая статья','<p>История</p>','article',true,now())
            """), {"id": historical})
        migrate(names[0], "head")
        from components.editorial_drafts import create_draft, read_draft, save_draft, publish_draft
        from components.editorial_media import prepare_editor_image, store_editor_image
        from components.auth.editor_sessions import issue_after_verified_login

        with Session(source) as db, db.begin():
            self.assertEqual(db.scalar(text("SELECT content FROM publications WHERE id=:id AND is_published"), {"id": historical}), "<p>История</p>")
            self.assertEqual(db.scalar(text("SELECT content FROM publication_published_revisions WHERE publication_id=:id AND version=0"), {"id": historical}), "<p>История</p>")
            private = create_draft(db, slug="unpublished-fixture", title="Черновик")
            public = create_draft(db, slug="published-fixture", title="Статья")
            png = BytesIO()
            Image.new("RGB", (2, 2), "red").save(png, format="PNG")
            prepared = prepare_editor_image(png.getvalue(), "image/png", "fixture.png")
            asset = UUID(store_editor_image(db, prepared)["id"])
            marker = f'<img data-logos-editor-image="{asset}" alt="Снимок">'
            for draft in (private, public):
                save_draft(db, draft.publication_id, expected_version=0, editor_uid=user,
                           title="Редакция 1", content="<p>Первая версия</p>")
                save_draft(db, draft.publication_id, expected_version=1, editor_uid=user,
                           title="Редакция 2", content="<p>Вторая версия</p>" + marker)
            token = issue_after_verified_login(db, user)
            publish_draft(db, public.publication_id, expected_version=2, editor_token=token, include_images=True)
            from components.editor_entry_settings import initialize_entry
            initialize_entry(db,'/backup-editor-fixture',static_url='/static')
            from components.editorial_metadata import write_registry
            write_registry(db,'publication-types',{'name':'Стендовый тип','review_date_applicable':True})
            write_registry(db,'works',{'title':'Синтетическое произведение','kind':'other','year':None,'genre':'','creators':'','characters':'','questions':''})
            write_registry(db,'collections',{'slug':'backup-course','title':'Стендовое пособие','description':'','kind':'course','sort_order':0,'is_visible':False,'sections':[{'title':'Главы','publication_ids':[str(public.publication_id),str(private.publication_id)]}]})

        def snapshot(eng):
            tables = ("alembic_version", "publications", "publication_draft_revisions",
                      "publication_published_revisions", "media_assets", "publication_image_snapshots", "users", "editor_grants",
                      "categories", "category_slug_aliases", "editorial_authors", "editorial_sources", "site_settings", "site_logo_snapshot", "pages", "page_blocks",
                      "publication_editorial_workflow", "publication_editorial_workflow_events", "editorial_publication_types", "editorial_collections", "editorial_works", "editor_entry_settings")
            with eng.connect() as conn:
                return {table: conn.execute(text(
                    f"SELECT to_jsonb(t)::text FROM {table} AS t ORDER BY to_jsonb(t)::text"
                )).scalars().all() for table in tables}

        expected = snapshot(source)
        with tempfile.TemporaryDirectory(prefix="logos-backup-rehearsal-") as work:
            folder = Path(work)
            source_static = folder / "source" / "static"
            source_static.mkdir(parents=True)
            (source_static / "public-fixture.txt").write_bytes(b"synthetic static bytes")
            archive = folder / "files.tar"
            dump = folder / "database.dump"
            with tarfile.open(archive, "w") as tar:
                tar.add(source_static, arcname="static")
            cli_env = {**env, "PGPASSWORD": env["DB_PASSWORD"]}
            endpoint = ["--host", "127.0.0.1", "--port", env["DB_PORT"], "--username", env["DB_USER"]]
            subprocess.run(["pg_dump", *endpoint, "--format=custom", "--no-owner", "--no-acl",
                            "--file", str(dump), names[0]], env=cli_env, check=True)
            hashes = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in (archive, dump)}
            # Simulate newer work that a rollback must NOT overwrite.
            with Session(source) as db, db.begin():
                save_draft(db, private.publication_id, expected_version=2, editor_uid=user,
                           title="После резервирования", content="<p>Новые данные</p>")
            (source_static / "newer.txt").write_text("newer material")
            subprocess.run(["pg_restore", *endpoint, "--exit-on-error", "--no-owner", "--no-privileges",
                            "--dbname", names[1], str(dump)], env=cli_env, check=True)
            target = folder / "restored"
            target.mkdir()
            with tarfile.open(archive) as tar:
                tar.extractall(target, filter="data")
            self.assertEqual(hashes, {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in hashes})
            migrate(names[1], "head")
            self.assertEqual(snapshot(restored), expected)
            self.assertNotEqual(snapshot(source), expected)
            with Session(source) as db:
                self.assertEqual(read_draft(db, private.publication_id).version, 3)
            with Session(restored) as db:
                self.assertEqual(read_draft(db, private.publication_id).version, 2)
                image = db.scalar(text("SELECT id FROM publication_image_snapshots WHERE publication_id=:id"),
                                  {"id": public.publication_id})
            self.assertTrue((source_static / "newer.txt").is_file())
            self.assertFalse((target / "static/newer.txt").exists())
            self.assertEqual((target / "static/public-fixture.txt").read_bytes(),
                             (source_static / "public-fixture.txt").read_bytes())
            self.check_restored_http(env, names[1], target, public.publication_id, image, asset, prepared[3])

    @staticmethod
    def drop(control, name):
        with control.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))

    def check_restored_http(self, env, name, target, publication, image, source_asset, expected_image):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = str(sock.getsockname()[1])
        origin = "https://127.0.0.1:" + port
        cert, key = target / "cert.pem", target / "key.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
                        "-keyout", str(key), "-out", str(cert)], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        runtime = {**env, "DB_NAME": name, "SERVER_PORT": port, "FRONTEND_PORT": port,
                   "LOGOS_EDITOR_ORIGIN": origin, "PYTHONPATH": os.pathsep.join(filter(None,(str(ROOT),env.get("PYTHONPATH"))))}
        opener = build_opener(ProxyHandler({}), HTTPSHandler(context=ssl.create_default_context(cafile=str(cert))))

        def get(path, headers=None):
            try:
                with opener.open(Request(origin + path, headers=headers or {}), timeout=2) as res:
                    return res.status, res.read()
            except HTTPError as exc:
                return exc.code, exc.read()

        with (target / "server.log").open("wb") as log:
            server = subprocess.Popen([sys.executable, "-m", "uvicorn", "app:app", "--no-proxy-headers",
                "--host", "127.0.0.1", "--port", port, "--ssl-certfile", str(cert), "--ssl-keyfile",
                str(key)], cwd=target, env=runtime, stdout=log, stderr=log)
            try:
                for _ in range(60):
                    if server.poll() is not None:
                        self.fail("Restored synthetic HTTPS server exited")
                    try:
                        if get("/openapi.json")[0] == 200:
                            break
                    except (URLError, TimeoutError):
                        time.sleep(.25)
                else:
                    self.fail("Restored HTTPS server not ready")
                path = "/api/public/v1/sites/logos/publications/"
                status, body = get(path + "published-fixture")
                self.assertEqual(status, 200)
                content = json.loads(body)["item"]["content"]
                image_path = f"{path}{publication}/images/{image}"
                self.assertIn(image_path, content)
                self.assertNotIn(str(source_asset), content)
                self.assertEqual(get(image_path), (200, expected_image))
                self.assertEqual(get(f"{path}{publication}/images/{source_asset}")[0], 404)
                self.assertEqual(get(path + "unpublished-fixture")[0], 404)
                self.assertEqual(get("/api/editor/materials")[0], 403)
                self.assertEqual(get("/api/editor/materials", {"Origin": origin})[0], 401)
                self.assertEqual(get("/static/public-fixture.txt"), (200, b"synthetic static bytes"))
            finally:
                server.terminate()
                try:
                    server.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait()
