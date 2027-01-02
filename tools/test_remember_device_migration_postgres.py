"""Rehearse the canonical remember-device migration order on synthetic PostgreSQL."""
import hashlib
import os
from pathlib import Path
import subprocess
import sys
from unittest import TestCase
from uuid import uuid4

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL

ROOT = Path(__file__).resolve().parents[1]
M09 = "logos_0029_note_transfer"
REMEMBER = "logos_auth_remember_device"
M10 = "logos_0030_change_proposals"


class RememberDeviceMigration(TestCase):
    def test_linear_history_and_existing_rows_survive_upgrade(self):
        env = os.environ.copy()
        self.assertEqual(env.get("DB_HOST"), "127.0.0.1")
        self.assertEqual(env.get("DB_NAME"), "logos_editor_test")
        self.assertTrue(env.get("DB_USER") and env.get("DB_PASSWORD"))
        self.assertTrue(1024 <= int(env["DB_PORT"]) <= 65535)
        scripts = ScriptDirectory.from_config(Config(str(ROOT / "alembic.ini")))
        heads = scripts.get_heads()
        self.assertEqual(len(heads), 1, heads)
        revisions = {rev.revision: rev for rev in scripts.walk_revisions()}
        self.assertEqual(revisions[REMEMBER].down_revision, M09)
        if M10 in revisions:
            self.assertEqual(revisions[M10].down_revision, REMEMBER)
        else:
            self.assertEqual(heads, [REMEMBER])

        name = f"logos_remember_chain_{uuid4().hex[:12]}_test"

        def engine(database):
            return create_engine(URL.create("postgresql", username=env["DB_USER"],
                password=env["DB_PASSWORD"], host=env["DB_HOST"], port=int(env["DB_PORT"]),
                database=database))

        control = engine(env["DB_NAME"])
        self.addCleanup(control.dispose)
        with control.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(text(f'CREATE DATABASE "{name}"'))
        self.addCleanup(self.drop, control, name)
        db = engine(name)
        self.addCleanup(db.dispose)

        def migrate(action, revision, succeeds=True):
            result = subprocess.run([sys.executable, "-m", "alembic", action, revision],
                cwd=ROOT, env={**env, "DB_NAME": name}, capture_output=True, text=True)
            if succeeds:
                self.assertEqual(result.returncode, 0, result.stderr)
            else:
                self.assertNotEqual(result.returncode, 0, result.stderr)
            return result.stderr

        def current():
            with db.connect() as conn:
                return conn.scalars(text("SELECT version_num FROM alembic_version")).all()

        migrate("upgrade", M09)
        self.assertEqual(current(), [M09])
        owner, article, note = uuid4(), uuid4(), uuid4()
        token_hash = hashlib.sha256(b"synthetic-old-session").hexdigest()
        with db.begin() as conn:
            conn.execute(text("""INSERT INTO users(uid,phone,email,password,firstname,surname,
                patronymic,monc,holy_orders,role,user_image,status,register_date,is_deleted)
                VALUES(:uid,:phone,:email,'fixture-only','Test','','',false,false,999,'fixture','offline',now(),false)"""),
                {"uid": owner, "phone": str(owner), "email": f"{owner}@example.test"})
            conn.execute(text("INSERT INTO editor_grants(user_uid,editor_role) VALUES(:uid,'author')"), {"uid": owner})
            conn.execute(text("""INSERT INTO editor_sessions(token_digest,user_uid,expires_at)
                VALUES(:hash,:uid,now()+interval '8 hours')"""), {"hash": token_hash, "uid": owner})
            conn.execute(text("""INSERT INTO publications(id,slug,title,content,source_type,is_published,owner_uid,draft_version)
                VALUES(:id,'migration-chain-fixture','Article','<p>Article</p>','article',false,:uid,1)"""),
                {"id": article, "uid": owner})
            conn.execute(text("""INSERT INTO publication_draft_revisions(publication_id,version,editor_uid,title,content)
                VALUES(:id,1,:uid,'Article','<p>Article</p>')"""), {"id": article, "uid": owner})
            conn.execute(text("""INSERT INTO author_notes(id,owner_uid,title,content,content_format,provenance_detail,status,version,creation_hash)
                VALUES(:id,:uid,'Note','Note text','text','','active',1,:hash)"""),
                {"id": note, "uid": owner, "hash": token_hash})
            conn.execute(text("""INSERT INTO author_note_revisions(note_id,version,actor_uid,snapshot,operation)
                VALUES(:id,1,:uid,'{"content":"Note text"}','create')"""), {"id": note, "uid": owner})

        def snapshot():
            with db.connect() as conn:
                return {table: conn.scalars(text(
                    f"SELECT (to_jsonb(t)-'idle_expires_at')::text FROM {table} AS t ORDER BY 1"
                )).all() for table in ("users", "editor_grants", "editor_sessions",
                    "publications", "publication_draft_revisions", "author_notes", "author_note_revisions")}

        expected = snapshot()
        migrate("upgrade", REMEMBER)
        self.assertEqual(current(), [REMEMBER])
        self.assertEqual(snapshot(), expected)
        with db.connect() as conn:
            self.assertIsNone(conn.scalar(text("SELECT idle_expires_at FROM editor_sessions WHERE token_digest=:hash"),
                {"hash": token_hash}))
        # A schema-only reversal is safe before any remembered-device history exists.
        migrate("downgrade", M09)
        self.assertEqual(current(), [M09])
        self.assertEqual(snapshot(), expected)
        migrate("upgrade", REMEMBER)
        if M10 in revisions:
            migrate("upgrade", M10)
            self.assertEqual(current(), [M10])
            self.assertEqual(snapshot(), expected)
            migrate("downgrade", REMEMBER)  # No proposal history yet.
            self.assertEqual(current(), [REMEMBER])
            self.assertEqual(snapshot(), expected)
            migrate("upgrade", M10)
        migrate("upgrade", "head")
        self.assertEqual(current(), heads)
        self.assertEqual(snapshot(), expected)

        # A remembered row cannot be silently removed or shortened by downgrade.
        with db.begin() as conn:
            conn.execute(text("""UPDATE editor_sessions SET expires_at=created_at+interval '30 days',
                idle_expires_at=created_at+interval '7 days' WHERE token_digest=:hash"""), {"hash": token_hash})
        # The complete linear chain must be reversible down to REMEMBER with
        # empty descendant tables, but not through REMEMBER with its history.
        migrate("downgrade", REMEMBER)
        self.assertEqual(current(), [REMEMBER])
        remembered = snapshot()
        error = migrate("downgrade", M09, succeeds=False)
        self.assertIn("Remembered session history must be resolved", error)
        self.assertEqual(current(), [REMEMBER])
        self.assertEqual(snapshot(), remembered)

    @staticmethod
    def drop(control, name):
        with control.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
