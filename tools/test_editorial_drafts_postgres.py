"""Интеграционный тест на отдельной БД с применёнными миграциями."""
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest import TestCase, skipUnless
from uuid import uuid4

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from components.editorial_drafts import DraftConflict, DraftNotFound, read_draft, save_draft

_DSN = os.getenv("LOGOS_EDITOR_TEST_DSN")


@skipUnless(_DSN, "Требуется отдельная PostgreSQL для редакторского теста")
class DraftContract(TestCase):
    def setUp(self):
        target = make_url(_DSN)
        if target.host != "127.0.0.1" or not (target.database or "").endswith("_test"):
            self.fail("Только локальная тестовая база с суффиксом _test")
        self.engine = create_engine(target, connect_args={"options": "-c statement_timeout=5000"})
        self.addCleanup(self.engine.dispose)
        self.draft_id, self.published_id, self.user = uuid4(), uuid4(), uuid4()
        with self.engine.begin() as conn:
            conn.execute(text("""
                INSERT INTO users(uid,phone,email,password,firstname,surname,patronymic,monc,holy_orders,
                                  role,user_image,status,register_date,is_deleted)
                VALUES(:uid,:phone,:email,'fixture-only','Тест','Редактор','Тест',false,false,
                       999,'fixture','offline',now(),false)
            """), {"uid": self.user, "phone": str(self.user), "email": f"{self.user}@example.test"})
            for publication_id, published in [(self.draft_id, False), (self.published_id, True)]:
                conn.execute(text("""
                    INSERT INTO publications(id,slug,title,content,source_type,is_published,published_at)
                    VALUES(:id,:slug,'Исходный заголовок','Исходный текст','article',:published,now())
                """), {"id": publication_id, "slug": str(publication_id), "published": published})
        self.addCleanup(self.remove_fixtures)

    def remove_fixtures(self):
        with self.engine.begin() as conn:
            for publication_id in (self.draft_id, self.published_id):
                conn.execute(text("DELETE FROM publications WHERE id=:id"), {"id": publication_id})
            conn.execute(text("DELETE FROM users WHERE uid=:uid"), {"uid": self.user})

    def save(self, session, expected, title="Редакция", content="Черновик", publication_id=None):
        return save_draft(session, publication_id or self.draft_id, expected_version=expected,
                          editor_uid=self.user, title=title, content=content)

    def test_append_noop_author_and_atomic_rollback(self):
        with Session(self.engine) as session, session.begin():
            initial = read_draft(session, self.draft_id)
            self.assertEqual((initial.version, initial.content), (0, "Исходный текст"))
            self.assertEqual(self.save(session, 0).version, 1)
            self.assertEqual(self.save(session, 1).version, 1)

        with Session(self.engine) as session:
            self.assertEqual(self.save(session, 1, title="Не зафиксировано").version, 2)
            session.rollback()

        with Session(self.engine) as session, session.begin():
            self.assertEqual(read_draft(session, self.draft_id).version, 1)
            self.assertEqual(self.save(session, 1, title="Редакция 2").version, 2)
            history = session.execute(text("""
                SELECT version, title, editor_uid FROM publication_draft_revisions
                WHERE publication_id=:id ORDER BY version
            """), {"id": self.draft_id}).all()
            self.assertEqual(history, [(1, "Редакция", self.user), (2, "Редакция 2", self.user)])
            baseline = session.execute(text("""
                SELECT title, content, is_published FROM publications WHERE id=:id
            """), {"id": self.draft_id}).one()
            self.assertEqual(baseline, ("Исходный заголовок", "Исходный текст", False))

    def test_two_independent_tabs_cannot_overwrite(self):
        ready = Barrier(2)

        def tab(title):
            with Session(self.engine) as session, session.begin():
                initial = read_draft(session, self.draft_id)
                ready.wait(timeout=5)
                try:
                    return ("saved", self.save(session, initial.version, title=title).version, title)
                except DraftConflict as conflict:
                    return ("conflict", conflict.current_version, title)

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(tab, ("Вкладка A", "Вкладка B")))
        self.assertCountEqual([(state, version) for state, version, _ in outcomes],
                              [("saved", 1), ("conflict", 1)])
        winner = next(title for state, _, title in outcomes if state == "saved")
        with Session(self.engine) as session:
            self.assertEqual(read_draft(session, self.draft_id).title, winner)

    def test_published_missing_and_invalid_rejected(self):
        with Session(self.engine) as session, session.begin():
            for publication_id in (self.published_id, uuid4()):
                with self.assertRaises(DraftNotFound):
                    read_draft(session, publication_id)
                with self.assertRaises(DraftNotFound):
                    self.save(session, 0, publication_id=publication_id)
            for version, title, content in [(True, "Заголовок", ""), (0, " ", ""), (0, "Тема", "ю" * 140000)]:
                with self.assertRaises(ValueError):
                    self.save(session, version, title, content)
            self.assertEqual(read_draft(session, self.draft_id).version, 0)
