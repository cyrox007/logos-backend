"""Интеграционный тест на отдельной БД с применёнными миграциями."""
import os
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from threading import Barrier
from unittest import TestCase, skipUnless
from unittest.mock import patch
from uuid import UUID, uuid4

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from components.editorial_drafts import (
    CategoryLimitReached, DraftConflict, DraftNotFound, PublicationSlugTaken, create_draft, create_editor_category,
    publish_draft, read_draft, save_draft, publication_lifecycle, list_published_revisions,
    render_draft_html, render_reading_html,
)
from components.auth.editor_sessions import (
    EditorAccessDenied, issue_after_verified_login, login_with_editor_access_key,
    resolve_editor, revoke_editor_session, rotate_editor_access_key,
    approve_qr_login, finish_qr_login, login_with_editor_password, preview_qr_login,
    set_editor_password, start_qr_login,
)

_DSN = os.getenv("LOGOS_EDITOR_TEST_DSN")


_GRAPH_ITEMS = "<li>Начало</li><li>Да</li><li>Нет</li><li>Итог</li>"
_GRAPH = '<ol data-logos-block="flow-graph" data-logos-edges="1:2,1:3,2:4,3:4">' + _GRAPH_ITEMS + "</ol>"
_GRAPH_READING = _GRAPH.replace('"><li>', '" role="list"><li>', 1)


class FlowReadingContract(TestCase):
    def test_graph_join_is_canonical_and_old_flows_remain_unchanged(self):
        unsorted = _GRAPH.replace("1:2,1:3,2:4,3:4", "3:4,1:2,2:4,1:3")
        old = '<ol data-logos-block="flow"><li>Первый</li><li>Второй</li></ol>'
        old_reading = old.replace('"><li>', '" role="list"><li>', 1)
        self.assertEqual(render_reading_html(unsorted + old + _GRAPH), _GRAPH_READING + old_reading + _GRAPH_READING)

    def test_invalid_graph_metadata_falls_back_to_readable_list(self):
        plain = "<ol>" + _GRAPH_ITEMS + "</ol>"
        for edges in ("", "1:2,3:4", "1:2,1:3,2:4,4:2", "1:2,1:2,1:3,2:4",
                      "1:2,1:3,1:13", "01:2,1:3,2:4", "1:2,1:3,2:4," * 12,
                      "1:2,1:3"):
            with self.subTest(edges=edges):
                self.assertEqual(render_reading_html(_GRAPH.replace("1:2,1:3,2:4,3:4", edges)), plain)
        duplicate = _GRAPH.replace(' data-logos-edges=', ' data-logos-edges="1:2" data-logos-edges=', 1)
        self.assertEqual(render_reading_html(duplicate), plain)
        nested = _GRAPH.replace("Итог</li>", "Итог<ul><li>Подпункт</li></ul></li>")
        self.assertNotIn("data-logos-edges", render_reading_html(nested))
        self.assertNotIn("data-logos-edges", render_reading_html(_GRAPH.removesuffix("</ol>")))


_LANES = ('<figure><figcaption>Синтетические пути</figcaption><p><strong>Общий узел</strong></p>'
          '<ol data-logos-block="flow-lanes"><li><strong>Север</strong><ol data-logos-block="flow-lane">'
          '<li><b>↓</b> <strong>Альфа</strong><p>Описание</p></li><li>Бета</li></ol></li>'
          '<li><ol data-logos-block="flow-lane"><li><b>↓</b> Гамма</li></ol></li></ol></figure>')


class ParallelLaneReadingContract(TestCase):
    def test_explicit_lanes_preserve_text_and_passive_markers(self):
        from components.editorial_article_import import _ImportSource
        expected = _LANES.replace('data-logos-block="flow-lanes"', 'data-logos-block="flow-lanes" role="list"').replace('data-logos-block="flow-lane"', 'data-logos-block="flow-lane" role="list"')
        self.assertEqual(render_reading_html(_LANES), expected)
        self.assertEqual(render_draft_html(None, _LANES), expected)
        self.assertEqual(_ImportSource(_LANES).mapped({}), _LANES)
        self.assertEqual(expected.count('↓'), 2)
        third = '<li><strong>Восток</strong><ol data-logos-block="flow-lane"><li>Дельта</li></ol></li>'
        three = _LANES.removesuffix('</ol></figure>') + third + '</ol></figure>'
        rendered = render_reading_html(three)
        self.assertEqual(rendered.count('data-logos-block="flow-lane" role="list"'), 3)
        self.assertEqual(rendered.count('↓'), 2)
        self.assertEqual(_ImportSource(three).mapped({}), three)

    def test_full_scale_synthetic_parallel_cells_and_literal_arrows(self):
        from tools.parallel_lane_fixture import full_scale_parallel
        from components.editorial_article_import import _ImportSource
        raw = full_scale_parallel()
        expected = full_scale_parallel(role=True)
        self.assertEqual(raw.count('↓'), 21)
        self.assertEqual(raw.count('<strong>Узел '), 35)
        self.assertEqual(raw.count('<strong>Общий контроль '), 1)
        self.assertEqual(render_reading_html(raw), expected)
        self.assertEqual(render_draft_html(None, raw), expected)
        self.assertEqual(_ImportSource(raw).mapped({}), raw)

    def test_invalid_structure_falls_back_and_strict_import_rejects(self):
        from components.editorial_article_import import _ImportSource, ImportError
        malformed = [
            _LANES.replace('<figure>', '<blockquote>').replace('</figure>', '</blockquote>'),
            _LANES.replace('</figcaption>', '</figcaption><p>Лишний верх</p>'),
            _LANES.replace('</ol></figure>', '</ol><p>Лишний нижний блок</p></figure>'),
            _LANES.replace('<b>↓</b>', '<b>Текст вместо стрелки</b>', 1),
            _LANES.replace('<li><ol data-logos-block="flow-lane"><li><b>↓</b> Гамма</li></ol></li>', ''),
            _LANES.replace('<li>Бета</li>', '<li>Бета</li>' * 13),
            _LANES.replace('<li>Бета</li>', '<li><ul><li>Бета</li></ul></li>'),
            _LANES.replace('data-logos-block="flow-lanes"', 'data-logos-block="flow-lanes" data-logos-block="flow"'),
            _LANES.replace('data-logos-block="flow-lane"', 'data-logos-block="flow-graph"', 1),
            _LANES.replace('<li>Бета</li>', '<li><b>↓</b></li>'),
            '<ol data-logos-block="flow-lane"><li>Скрытый путь</li></ol>',
            _LANES.replace('Описание', '<svg><script>alert(1)</script></svg>'),
        ]
        for raw in malformed:
            with self.subTest(raw=raw[:90]):
                rendered = render_reading_html(raw)
                self.assertNotIn('data-logos-block="flow-lanes"', rendered)
                self.assertNotIn('data-logos-block="flow-lane"', rendered)
                self.assertNotIn('alert(1)', rendered)
                with self.assertRaises(ImportError):
                    _ImportSource(raw)




class CitationReadingContract(TestCase):
    def test_footnote_call_and_return_share_existing_heading_fragment_rules(self):
        article = (
            '<h2 id="sources">Источники</h2>'
            '<p id="call-first">Тезис <sup><a href="#note-first">[1]</a></sup></p>'
            '<ol><li id="note-first">Примечание <a href="#call-first">Назад</a></li></ol>'
            '<p><a href="/catalog/articles/companion">Связанная статья</a></p>'
        )
        expected = article.replace('id="', 'id="logos-section-').replace('href="#', 'href="#logos-section-')
        self.assertEqual(render_reading_html(article), expected)

    def test_explicit_citations_preserve_multiple_passive_https_links(self):
        raw = ('<p id="call-one">Тезис <sup><a href="#note-one">1</a></sup></p>'
               '<ol><li id="note-one"><a data-logos-citation="true" href="https://example.test/a?x=1&amp;y=2" onclick="bad()">Первая</a>'
               '<a href="https://example.test/b" data-logos-citation="true" target="evil">Вторая</a>'
               '<a href="#call-one">Назад</a></li></ol>')
        expected = ('<p id="logos-section-call-one">Тезис <sup><a href="#logos-section-note-one">1</a></sup></p>'
                    '<ol><li id="logos-section-note-one"><a href="https://example.test/a?x=1&amp;y=2" data-logos-citation="true" rel="noopener noreferrer">Первая</a>'
                    '<a href="https://example.test/b" data-logos-citation="true" rel="noopener noreferrer">Вторая</a>'
                    '<a href="#logos-section-call-one">Назад</a></li></ol>')
        self.assertEqual(render_reading_html(raw), expected)
        self.assertEqual(render_draft_html(None,raw), expected)

    def test_citations_do_not_broaden_ordinary_link_or_embed_policy(self):
        from html import escape
        for url in ('http://example.test/', '//example.test/', 'javascript:alert(1)', 'data:text/html,bad',
                    'https://user:pass@example.test/', 'https://example.test:wrong/', 'https://example.test/a%0d%0a',
                    'https://exa%6dple.test/', 'https://example.test/a\\b', 'https://example.test/a\x7f',
                    'https://example.test/\u200bghost', 'https://example.test/a b', 'https://', 'https://example.test/'+('a'*2048)):
            with self.subTest(url=url[:64]):
                self.assertEqual(render_reading_html('<p><a data-logos-citation="true" href="'+escape(url,quote=True)+'">Текст</a></p>'), '<p>Текст</p>')
        for attrs in ('', ' data-logos-citation="false"', ' data-logos-citation="true" data-logos-citation="true"',
                      ' data-logos-citation="true" href="https://other.invalid"'):
            self.assertEqual(render_reading_html('<a href="https://example.test/"'+attrs+'>Текст</a>'), 'Текст')
        self.assertEqual(render_reading_html('<iframe data-logos-citation="true" src="https://example.test">Не показывать</iframe>'), '')
        self.assertEqual(render_reading_html('<img data-logos-citation="true" src="https://example.test/image.png" alt="image">'), '')
        self.assertEqual(render_reading_html('<a data-logos-citation="true" href="#anchor">Внутренняя</a>'), '<a href="#logos-section-anchor">Внутренняя</a>')

    def test_citation_authority_rejects_empty_userinfo_but_not_at_in_resource(self):
        for url in ('https://@example.test/', 'https://:@example.test/'):
            with self.subTest(url=url):
                raw = f'<p><a data-logos-citation="true" href="{url}">Текст</a></p>'
                self.assertEqual(render_reading_html(raw), '<p>Текст</p>')
                self.assertEqual(render_draft_html(None, raw), '<p>Текст</p>')
        url = 'https://example.test/a@b?x=c@d#source@e'
        raw = f'<a data-logos-citation="true" href="{url}">Источник</a>'
        expected = f'<a href="{url}" data-logos-citation="true" rel="noopener noreferrer">Источник</a>'
        self.assertEqual(render_reading_html(raw), expected)
        self.assertEqual(render_draft_html(None, raw), expected)

    def test_only_unique_valid_ids_on_allowed_targets_are_preserved(self):
        article = (
            '<h2 id="unique">Заголовок</h2><p id="unique">Дубль заголовка</p>'
            '<ol><li id="note-one" id="note-two">Два атрибута</li>'
            '<li id="note-one">Первый</li><li id="note-one">Дубль</li>'
            '<li id="NOT-A-FRAGMENT">Некорректный</li></ol>'
            '<strong id="outside">Другой тег</strong>'
        )
        self.assertEqual(
            render_reading_html(article),
            '<h2 id="logos-section-unique">Заголовок</h2><p>Дубль заголовка</p>'
            '<ol><li>Два атрибута</li><li id="logos-section-note-one">Первый</li>'
            '<li>Дубль</li><li>Некорректный</li></ol><strong>Другой тег</strong>',
        )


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
                    INSERT INTO publications(id,slug,title,content,source_type,is_published,published_at,published_version)
                    VALUES(:id,:slug,'Исходный заголовок','Исходный текст','article',:published,now(),CASE WHEN :published THEN 0 ELSE NULL END)
                """), {"id": publication_id, "slug": str(publication_id), "published": published})
            conn.execute(text("INSERT INTO publication_published_revisions(publication_id,version,title,content,published_at) SELECT id,0,title,content,published_at FROM publications WHERE id=:id"),{"id":self.published_id})
        self.addCleanup(self.remove_fixtures)

    def test_editor_password_is_explicit_and_reset_revokes_sessions(self):
        password = "isolated-test-password"
        login = f"editor-{self.user.hex}"
        with Session(self.engine) as db, db.begin():
            with self.assertRaises(EditorAccessDenied):
                set_editor_password(db, self.user, login, password)
            db.execute(text("INSERT INTO editor_grants(user_uid) VALUES(:id)"), {"id": self.user})
            with self.assertRaises(EditorAccessDenied):
                login_with_editor_password(db, login, "fixture-only")
            set_editor_password(db, self.user, login, password)
            stored = db.execute(text("SELECT password_digest FROM editor_grants WHERE user_uid=:u"),
                                {"u": self.user}).scalar_one()
            self.assertTrue(stored.startswith("$argon2id$"))
            self.assertNotIn(password, stored)
            with self.assertRaises(EditorAccessDenied):
                login_with_editor_password(db, login, "different-phrase")
            logged_in_token = login_with_editor_password(db, login.upper(), password)
            self.assertEqual(resolve_editor(db, logged_in_token), self.user)
            set_editor_password(db, self.user, login, "different-phrase")
            with self.assertRaises(EditorAccessDenied):
                resolve_editor(db, logged_in_token)
            with self.assertRaises(EditorAccessDenied):
                login_with_editor_password(db, login, password)
            self.assertEqual(resolve_editor(db, login_with_editor_password(db, login, "different-phrase")),
                             self.user)

    def test_editor_qr_requires_phone_and_creator_and_consumes_once(self):
        with Session(self.engine) as db, db.begin():
            db.execute(text("INSERT INTO editor_grants(user_uid) VALUES(:id)"), {"id": self.user})
            phone_token = issue_after_verified_login(db, self.user)
            request_id, browser = start_qr_login(db)
            second_id, second_browser = start_qr_login(db)
            expired_id, expired_browser = start_qr_login(db)
            db.execute(text("UPDATE editor_qr_logins SET expires_at=now()-interval '1 second' WHERE request_id=:id"),
                       {"id": expired_id})
            self.assertEqual(finish_qr_login(db, expired_id, expired_browser), ("gone", None))
            self.assertEqual(finish_qr_login(db, request_id, browser), ("pending", None))
            self.assertEqual(finish_qr_login(db, request_id, second_browser), ("gone", None))
            with self.assertRaises(EditorAccessDenied):
                approve_qr_login(db, request_id, None)
            self.assertRegex(preview_qr_login(db, request_id, phone_token), r"^[0-9]{6}$")
            self.assertTrue(approve_qr_login(db, request_id, phone_token))
            self.assertFalse(approve_qr_login(db, request_id, phone_token))
            result, new_token = finish_qr_login(db, request_id, browser)
            self.assertEqual(result, "signed_in")
            self.assertNotEqual(new_token, phone_token)
            self.assertEqual(resolve_editor(db, new_token), self.user)
            self.assertEqual(finish_qr_login(db, request_id, browser), ("gone", None))
            self.assertTrue(approve_qr_login(db, second_id, phone_token))
            revoke_editor_session(db, phone_token)
            self.assertEqual(finish_qr_login(db, second_id, second_browser), ("gone", None))
            db.execute(text("DELETE FROM editor_qr_logins WHERE request_id = ANY(:ids)"),
                       {"ids": [request_id, second_id, expired_id]})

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

    def test_two_creations_do_not_reuse_or_overwrite_slug(self):
        slug = f"concurrent-{self.draft_id}"
        ready = Barrier(2)

        def remove_created():
            with self.engine.begin() as conn:
                conn.execute(text("DELETE FROM publications WHERE slug=:slug"), {"slug": slug})
        self.addCleanup(remove_created)

        def tab(title):
            with Session(self.engine) as session, session.begin():
                ready.wait(timeout=5)
                try:
                    return create_draft(session, slug=slug, title=title)
                except PublicationSlugTaken:
                    return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(tab, ("Вкладка A", "Вкладка B")))
        self.assertEqual(outcomes.count(None), 1)
        winner = next(draft for draft in outcomes if draft is not None)
        with Session(self.engine) as session:
            self.assertEqual(read_draft(session, winner.publication_id), winner)
            self.assertEqual(session.execute(text("SELECT count(*) FROM publications WHERE slug=:slug"),
                                             {"slug": slug}).scalar_one(), 1)
            self.assertIsNone(session.execute(text("SELECT category_id FROM publications WHERE slug=:slug"),
                                              {"slug": slug}).scalar_one())

    def test_two_categories_cannot_exceed_public_catalog_limit(self):
        slugs = [f"limit-{uuid4()}", f"limit-{uuid4()}"]
        with self.engine.connect() as conn:
            limit = conn.execute(text("SELECT count(*) FROM categories")).scalar_one() + 1

        def cleanup_categories():
            with self.engine.begin() as conn:
                conn.execute(text("DELETE FROM categories WHERE slug = ANY(:slugs)"), {"slugs": slugs})

        self.addCleanup(cleanup_categories)
        start = Barrier(2)

        def create(slug):
            start.wait(timeout=5)
            try:
                with Session(self.engine) as db, db.begin():
                    create_editor_category(db, slug=slug, title="Проверка лимита")
                return "created"
            except CategoryLimitReached:
                return "limit"

        with patch("components.editorial_drafts.CATEGORY_LIMIT", limit), ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(pool.map(create, slugs), ["created", "limit"])
        with self.engine.connect() as conn:
            self.assertEqual(conn.execute(text("SELECT count(*) FROM categories")).scalar_one(), limit)

    def test_published_missing_and_invalid_rejected(self):
        with Session(self.engine) as session, session.begin():
            self.assertEqual(read_draft(session, self.published_id).status, "published")
            edited=self.save(session, 0, title="Новая рабочая версия", publication_id=self.published_id)
            self.assertEqual((edited.version, edited.published_version), (1,0))
            self.assertEqual(session.execute(text("SELECT title FROM publications WHERE id=:id"),{"id":self.published_id}).scalar_one(),"Исходный заголовок")
            missing=uuid4()
            with self.assertRaises(DraftNotFound):
                read_draft(session, missing)
            with self.assertRaises(DraftNotFound):
                self.save(session, 0, publication_id=missing)
            for version, title, content in [(True, "Заголовок", ""), (0, " ", ""), (0, "Тема", "ю" * (256 * 1024 + 1))]:
                with self.assertRaises(ValueError):
                    self.save(session, version, title, content)
            self.assertEqual(read_draft(session, self.draft_id).version, 0)

    def test_explicit_editor_grant_digest_and_immediate_revocation(self):
        def set_grant(session, granted):
            statement = (
                "INSERT INTO editor_grants(user_uid) VALUES(:uid)" if granted
                else "DELETE FROM editor_grants WHERE user_uid=:uid"
            )
            session.execute(text(statement), {"uid": self.user})

        with Session(self.engine) as session, session.begin():
            session.execute(text("UPDATE users SET role=1 WHERE uid=:uid"), {"uid": self.user})
            with self.assertRaises(EditorAccessDenied):
                issue_after_verified_login(session, self.user)
            set_grant(session, True)
            first = issue_after_verified_login(session, self.user)
            second = issue_after_verified_login(session, self.user)
            self.assertNotEqual(first, second)
            self.assertEqual(resolve_editor(session, first), self.user)
            self.assertEqual(resolve_editor(session, second), self.user)
            stored = session.execute(text("""
                SELECT token_digest, extract(epoch FROM expires_at - created_at)
                FROM editor_sessions WHERE user_uid=:uid
            """), {"uid": self.user}).all()
            self.assertCountEqual(stored, [(sha256(k.encode()).hexdigest(), 28800) for k in (first, second)])
            self.assertTrue(revoke_editor_session(session, first))
            self.assertFalse(revoke_editor_session(session, first))
            with self.assertRaises(EditorAccessDenied):
                resolve_editor(session, first)

        with Session(self.engine) as session, session.begin():
            self.assertEqual(resolve_editor(session, second), self.user)
            set_grant(session, False)
            set_grant(session, True)
            with self.assertRaises(EditorAccessDenied):
                resolve_editor(session, second)
            self.assertEqual(resolve_editor(session, issue_after_verified_login(session, self.user)), self.user)

    def test_expired_malformed_and_deleted_editor_sessions_are_rejected(self):
        with Session(self.engine) as session, session.begin():
            session.execute(text("INSERT INTO editor_grants(user_uid) VALUES(:uid)"), {"uid": self.user})
            key = issue_after_verified_login(session, self.user)
            active_key = issue_after_verified_login(session, self.user)
            session.execute(text("""
                UPDATE editor_sessions SET created_at=now()-interval '9 hours', expires_at=now()-interval '1 hour'
                WHERE token_digest=:digest
            """), {"digest": sha256(key.encode()).hexdigest()})
            for token in ("", "legacy-token", "logos_ed_" + "0" * 64, key):
                with self.assertRaises(EditorAccessDenied):
                    resolve_editor(session, token)
            session.execute(text("UPDATE users SET is_deleted=true WHERE uid=:uid"), {"uid": self.user})
            with self.assertRaises(EditorAccessDenied):
                resolve_editor(session, active_key)
            with self.assertRaises(EditorAccessDenied):
                issue_after_verified_login(session, self.user)

    def test_publish_reviewed_version_only_with_active_editor_and_keep_history(self):
        def state(session):
            return session.execute(text("""
                SELECT title, content, is_published, draft_version
                FROM publications WHERE id=:id
            """), {"id": self.draft_id}).one()

        with Session(self.engine) as session, session.begin():
            session.execute(text("INSERT INTO editor_grants(user_uid) VALUES(:uid)"), {"uid": self.user})
            old_token = issue_after_verified_login(session, self.user)
            token = issue_after_verified_login(session, self.user)
            self.save(session, 0, content="")
            with self.assertRaises(ValueError):
                publish_draft(session, self.draft_id, expected_version=1, editor_token=token)
            self.save(session, 1, title="Проверено", content="<p>Статья</p>")
            self.assertTrue(revoke_editor_session(session, old_token))
            with self.assertRaises(EditorAccessDenied):
                publish_draft(session, self.draft_id, expected_version=2, editor_token=old_token)
            with self.assertRaises(DraftConflict) as conflict:
                publish_draft(session, self.draft_id, expected_version=1, editor_token=token)
            self.assertEqual(conflict.exception.current_version, 2)
            self.assertEqual(state(session), ("Исходный заголовок", "Исходный текст", False, 2))

        with Session(self.engine) as session:
            publish_draft(session, self.draft_id, expected_version=2, editor_token=token)
            self.assertEqual(state(session), ("Проверено", "<p>Статья</p>", True, 2))
            session.rollback()

        with Session(self.engine) as session, session.begin():
            self.assertFalse(state(session).is_published)
            self.assertEqual(read_draft(session, self.draft_id).version, 2)
            self.assertEqual(publish_draft(
                session, self.draft_id, expected_version=2, editor_token=token,
            ).version, 2)
            published_at = session.execute(text("""
                SELECT published_at FROM publications WHERE id=:id
            """), {"id": self.draft_id}).scalar_one()
            self.assertIsNotNone(published_at)
            with self.assertRaises(DraftConflict):
                publish_draft(session, self.draft_id, expected_version=2, editor_token=token)
            self.assertEqual(publish_draft(session, self.draft_id, expected_version=2, expected_state_version=1, editor_token=token).published_version,2)
            self.assertEqual(session.execute(text("""
                SELECT published_at FROM publications WHERE id=:id
            """), {"id": self.draft_id}).scalar_one(), published_at)
            self.assertEqual(session.execute(text("""
                SELECT count(*) FROM publication_draft_revisions WHERE publication_id=:id
            """), {"id": self.draft_id}).scalar_one(), 2)

    def test_reviewed_graph_round_trips_from_private_preview_to_public_reading(self):
        with Session(self.engine) as session, session.begin():
            session.execute(text("INSERT INTO editor_grants(user_uid) VALUES(:uid)"), {"uid": self.user})
            editor_token = issue_after_verified_login(session, self.user)
            self.assertEqual(self.save(session, 0, content=_GRAPH).version, 1)
        with Session(self.engine) as session, session.begin():
            saved = read_draft(session, self.draft_id)
            self.assertEqual(saved.content, _GRAPH)
            self.assertEqual(render_draft_html(session, saved.content), _GRAPH_READING)
            self.assertFalse(session.execute(text(
                "SELECT is_published FROM publications WHERE id=:id"
            ), {"id": self.draft_id}).scalar_one())
            publish_draft(session, self.draft_id, expected_version=1, editor_token=editor_token)
        with Session(self.engine) as session:
            published = session.execute(text(
                "SELECT content FROM publications WHERE id=:id AND is_published"
            ), {"id": self.draft_id}).scalar_one()
            self.assertEqual(render_reading_html(published), _GRAPH_READING)

    def test_publish_confirmed_images_together_and_keep_the_library_private(self):
        from io import BytesIO
        from json import loads
        from unittest.mock import patch

        from PIL import Image
        from starlette.requests import Request

        from components.editorial_drafts import PrivateDraftImages
        from components.editorial_media import prepare_editor_image, read_editor_image, store_editor_image
        from handlers.main import handlers

        output = BytesIO()
        Image.new("RGB", (2, 2)).save(output, format="PNG")
        png = prepare_editor_image(output.getvalue(), "image/png", "Проверка.png")
        with Session(self.engine) as db, db.begin():
            db.execute(text("INSERT INTO editor_grants(user_uid) VALUES(:uid)"), {"uid": self.user})
            token = issue_after_verified_login(db, self.user)
            source = UUID(store_editor_image(db, png)["id"])
            marker = f'<img data-logos-editor-image="{source}" alt="Проверка &amp; подпись">'
            caption = "<figcaption><em>Рис. 1.</em> Обзор &amp; детали</figcaption>"
            self.save(db, 0, content="<p>Снимок</p><figure>" + marker + caption + "</figure>" + marker)

        def remove_source():
            with self.engine.begin() as db:
                db.execute(text("DELETE FROM media_assets WHERE id=:uid"), {"uid": source})

        self.addCleanup(remove_source)
        request = Request({"type": "http", "method": "GET", "headers": []})
        head = Request({"type": "http", "method": "HEAD", "headers": []})
        with patch.object(handlers, "_public_content_engine", return_value=self.engine):
            with Session(self.engine) as db:
                with self.assertRaises(PrivateDraftImages):
                    publish_draft(db, self.draft_id, expected_version=1, editor_token=token)
                publish_draft(db, self.draft_id, expected_version=1, editor_token=token, include_images=True)
                self.assertEqual(handlers.get_public_publication(request, str(self.draft_id)).status_code, 404)
                db.rollback()
            with Session(self.engine) as db, db.begin():
                self.assertEqual(db.scalar(text("SELECT count(*) FROM publication_image_snapshots "
                                                "WHERE publication_id=:id"), {"id": self.draft_id}), 0)
                publish_draft(db, self.draft_id, expected_version=1, editor_token=token, include_images=True)
            article = loads(handlers.get_public_publication(request, str(self.draft_id)).body)["item"]
            with Session(self.engine) as db:
                copy_id = db.scalar(text("SELECT id FROM publication_image_snapshots "
                                         "WHERE publication_id=:id"), {"id": self.draft_id})
                original = read_editor_image(db, source)
                self.assertEqual(bytes(original.private_image), png[3])
                self.assertIs(db.scalar(text("SELECT is_public FROM media_assets WHERE id=:id"), {"id": source}), False)
            path = f"/api/public/v1/sites/logos/publications/{self.draft_id}/images/{copy_id}"
            image = f'<img src="{path}" alt="Проверка &amp; подпись" loading="lazy">'
            self.assertEqual(article["content"], "<p>Снимок</p><figure>" + image + caption + "</figure>" + image)
            self.assertNotIn(str(source), article["content"])
            response = handlers.get_public_publication_image(request, self.draft_id, copy_id)
            self.assertEqual((response.status_code, response.body), (200, png[3]))
            self.assertEqual(response.headers["content-type"], "image/png")
            metadata = handlers.get_public_publication_image(head, self.draft_id, copy_id)
            self.assertEqual((metadata.status_code, metadata.body), (200, b""))
            self.assertEqual(metadata.headers["content-length"], str(len(png[3])))
            self.assertEqual(handlers.get_public_publication_image(
                request, self.published_id, copy_id).status_code, 404)
            self.assertEqual(handlers.get_public_publication_image(
                request, self.draft_id, source).status_code, 404)

    def test_editor_access_key_is_distinct_and_rotation_revokes_sessions(self):
        with Session(self.engine) as session, session.begin():
            with self.assertRaises(EditorAccessDenied):
                rotate_editor_access_key(session, self.user)
            session.execute(text("INSERT INTO editor_grants(user_uid) VALUES(:uid)"), {"uid": self.user})
            self.assertIsNone(session.execute(text("""
                SELECT access_key_digest FROM editor_grants WHERE user_uid=:uid
            """), {"uid": self.user}).scalar_one())
            first = rotate_editor_access_key(session, self.user)
            old_session = login_with_editor_access_key(session, first)
            self.assertEqual(resolve_editor(session, old_session), self.user)
            stored = session.execute(text("""
                SELECT access_key_digest FROM editor_grants WHERE user_uid=:uid
            """), {"uid": self.user}).scalar_one()
            self.assertEqual(stored, sha256(first.encode()).hexdigest())
            for wrong in ("", "logos_key_" + "0" * 64, old_session):
                with self.assertRaises(EditorAccessDenied):
                    login_with_editor_access_key(session, wrong)

        with Session(self.engine) as session:
            not_committed = rotate_editor_access_key(session, self.user)
            session.rollback()

        with Session(self.engine) as session, session.begin():
            self.assertEqual(resolve_editor(session, old_session), self.user)
            with self.assertRaises(EditorAccessDenied):
                login_with_editor_access_key(session, not_committed)
            second = rotate_editor_access_key(session, self.user)
            self.assertNotEqual(first, second)
            with self.assertRaises(EditorAccessDenied):
                login_with_editor_access_key(session, first)
            with self.assertRaises(EditorAccessDenied):
                resolve_editor(session, old_session)
            new_session = login_with_editor_access_key(session, second)
            self.assertEqual(resolve_editor(session, new_session), self.user)
            session.execute(text("UPDATE users SET is_deleted=true WHERE uid=:uid"), {"uid": self.user})
            with self.assertRaises(EditorAccessDenied):
                login_with_editor_access_key(session, second)
            with self.assertRaises(EditorAccessDenied):
                resolve_editor(session, new_session)


@skipUnless(_DSN and os.getenv("LOGOS_EDITOR_TEST_HTTPS"), "Требуется запущенный HTTPS-стенд")
class EditorHTTPContract(TestCase):
    def test_key_cookie_versioned_draft_publication_and_logout(self):
        import json
        import ssl
        from hashlib import sha256
        from io import BytesIO
        from http.cookies import SimpleCookie
        from pathlib import Path
        from urllib.error import HTTPError
        from urllib.parse import quote, urlencode, urlsplit
        from urllib.request import Request, urlopen

        from PIL import Image, PngImagePlugin

        origin = os.environ["LOGOS_EDITOR_TEST_HTTPS"]
        host = urlsplit(origin).hostname
        target = make_url(_DSN)
        if host != "127.0.0.1" or target.host != host or not (target.database or "").endswith("_test"):
            self.fail("Только локальный HTTPS-стенд и БД с суффиксом _test")
        context = ssl.create_default_context(cafile=os.environ["LOGOS_EDITOR_TEST_CERT"])
        engine = create_engine(target)
        self.addCleanup(engine.dispose)
        uid = uuid4()
        publication_id = uuid4()
        other_drafts = [uuid4() for _ in range(21)]
        future_id = uuid4()
        media_ids = sorted(uuid4() for _ in range(21))
        upload_ids = []
        new_slug = f"new-{uuid4()}"
        attachment_slug = f"attachment-{uuid4()}"
        denied_slug = f"denied-{uuid4()}"
        parent_id, category_id = uuid4(), uuid4()
        created_category_slug = f"editor-category-{uuid4()}"
        with Session(engine) as db, db.begin():
            db.execute(text("INSERT INTO categories(id,slug,title) VALUES(:id,:slug,'Раздел')"),
                       {"id": parent_id, "slug": f"parent-{parent_id}"})
            db.execute(text("INSERT INTO categories(id,slug,title,parent_id) VALUES(:id,:slug,'Подраздел',:parent)"),
                       {"id": category_id, "slug": f"child-{category_id}", "parent": parent_id})
            db.execute(text("""
                INSERT INTO users(uid,phone,email,password,firstname,surname,patronymic,monc,holy_orders,
                                  role,user_image,status,register_date,is_deleted)
                VALUES(:id,:unique,:email,'fixture-only','Тест','Редактор','Тест',false,false,
                       999,'fixture','offline',now(),false)
            """), {"id": uid, "unique": str(uid), "email": f"{uid}@example.test"})
            db.execute(text("INSERT INTO editor_grants(user_uid) VALUES(:id)"), {"id": uid})
            db.execute(text("""
                INSERT INTO publications(id,slug,title,content,source_type,is_published)
                VALUES(:id,:slug,'Черновик','Начальный текст','article',false)
            """), {"id": publication_id, "slug": f"draft-{publication_id}"})
            key = rotate_editor_access_key(db, uid)
        def remove_user():
            with engine.begin() as conn:
                conn.execute(text("DELETE FROM media_assets WHERE id = ANY(:ids)"), {"ids": media_ids + upload_ids})
                conn.execute(text("DELETE FROM publications WHERE id = ANY(:ids)"),
                             {"ids": [publication_id, future_id, *other_drafts]})
                conn.execute(text("DELETE FROM publications WHERE slug IN (:new, :denied, :attachment)"),
                             {"new": new_slug, "denied": denied_slug, "attachment": attachment_slug})
                conn.execute(text("DELETE FROM category_slug_aliases WHERE slug=:slug"), {"slug": created_category_slug})
                conn.execute(text("DELETE FROM categories WHERE slug IN (:slug,:new)"), {"slug": created_category_slug, "new": created_category_slug + "-new"})
                conn.execute(text("DELETE FROM categories WHERE id=:id"), {"id": category_id})
                conn.execute(text("DELETE FROM categories WHERE id=:id"), {"id": parent_id})
                conn.execute(text("DELETE FROM users WHERE uid=:id"), {"id": uid})
        self.addCleanup(remove_user)

        def call(method, expected, payload=None, *, source=origin, cookie=None,
                 path="/api/editor/session", fetch_site=None, raw=None, extra=None, registered=True):
            headers = {}
            if source:
                headers["Origin"] = source
            if cookie:
                headers["Cookie"] = cookie
            if fetch_site:
                headers["Sec-Fetch-Site"] = fetch_site
            headers.update(extra or {})
            data = raw
            if payload is not None:
                data = json.dumps(payload).encode()
                headers["Content-Type"] = "application/json"
            req = Request(origin + path, method=method, data=data, headers=headers)
            try:
                result = urlopen(req, timeout=5, context=context)
            except HTTPError as exc:
                result = exc
            with result:
                self.assertEqual(result.status, expected)
                body = result.read()
                self.assertNotIn(key.encode(), body)
                if registered and path.startswith("/api/editor/") and expected != 405:
                    self.assertEqual(result.headers["Cache-Control"], "no-store")
                return result.headers, body

        no_origin, _ = call("POST", 403, {"access_key": key}, source=None)
        self.assertIsNone(no_origin["Set-Cookie"])
        invalid, _ = call("POST", 401, {"access_key": "test-key-not-issued"})
        self.assertIsNone(invalid["Set-Cookie"])
        call("POST", 413, {"access_key": "x" * 300})
        cookie_header, body = call("POST", 204, {"access_key": key})
        self.assertEqual(body, b"")
        self.assertNotIn("Domain=", cookie_header["Set-Cookie"])
        cookie = SimpleCookie(cookie_header["Set-Cookie"])
        editor = cookie["__Secure-logos-editor"]
        self.assertTrue(editor["secure"] and editor["httponly"])
        self.assertEqual(editor["samesite"].lower(), "strict")
        self.assertEqual(editor["path"], "/api/editor")
        self.assertEqual(editor["max-age"], "28800")
        given_cookie = f"{editor.key}={editor.value}"
        with Session(engine) as db:
            self.assertEqual(resolve_editor(db, editor.value), uid)
            db_count = db.execute(text("SELECT count(*) FROM editor_sessions WHERE user_uid=:id"),
                                  {"id": uid}).scalar_one()
            self.assertEqual(db_count, 1)
        call("GET", 200, path="/api/public/v1/sites/logos/publications/stable-fixture")
        draft = f"/api/editor/drafts/{publication_id}"
        call("GET", 401, path=draft)
        call("GET", 403, path=draft, cookie=given_cookie, source=None)
        _, initial = call("GET", 200, path=draft, cookie=given_cookie, source=None, fetch_site="same-origin")
        self.assertEqual(json.loads(initial), {"publication_id": str(publication_id), "version": 0,
                                              "title": "Черновик", "content": "Начальный текст", "published_version":None, "state_version":0, "status":"draft", "category_id":None, "metadata":None})
        category_path = "/api/editor/categories"
        category_payload = {"slug": created_category_slug, "title": "  Новая рубрика  ", "parent_id": str(parent_id)}
        call("POST", 401, category_payload, path=category_path)
        call("POST", 403, category_payload, path=category_path, cookie=given_cookie, source="https://elsewhere.test")
        call("POST", 403, category_payload, path=category_path, cookie=given_cookie, source=None)
        for override in ({"title": " "}, {"title": "я" * 51}, {"slug": "bad/slug"},
                         {"parent_id": str(uuid4())}, {"parent_id": True}, {"extra": "не поле"}):
            call("POST", 422, category_payload | override, path=category_path, cookie=given_cookie)
        _, created_category = call("POST", 201, category_payload, path=category_path, cookie=given_cookie)
        created_category = json.loads(created_category)
        UUID(created_category["id"])
        self.assertEqual(created_category, {"id": created_category["id"], "slug": created_category_slug,
                                            "title": "Новая рубрика", "parent_id": str(parent_id)})
        call("POST", 409, category_payload | {"title": "Не перезаписывать"}, path=category_path, cookie=given_cookie)
        _, public_category_rows = call("GET", 200, path="/api/public/v1/sites/logos/categories")
        public_category = next(row for row in json.loads(public_category_rows)["items"]
                               if row["slug"] == created_category_slug)
        self.assertEqual({key: public_category[key] for key in created_category}, created_category)
        call("DELETE", 405, path=category_path, cookie=given_cookie)
        category_route = category_path + "/" + created_category["id"]
        _, registry = call("GET", 200, path=category_path, cookie=given_cookie)
        row = next(item for item in json.loads(registry)["items"] if item["id"] == created_category["id"])
        change = {"slug": created_category_slug + "-new", "title": "Переименована",
                  "parent_id": str(parent_id), "description": "Сведения",
                  "seo_title": "Рубрика", "seo_description": "Описание",
                  "is_visible": False, "sort_order": 42, "expected_version": row["category_version"]}
        call("PUT", 401, change, path=category_route)
        call("PUT", 200, change, path=category_route, cookie=given_cookie)
        call("PUT", 409, change, path=category_route, cookie=given_cookie)
        call("POST", 409, category_payload, path=category_path, cookie=given_cookie)
        _, visible_categories = call("GET", 200, path="/api/public/v1/sites/logos/categories")
        self.assertNotIn(change["slug"], [item["slug"] for item in json.loads(visible_categories)["items"]])
        call("DELETE", 409, {"expected_version": 1}, path=category_route, cookie=given_cookie)
        call("PUT", 422, {**change, "expected_version":1, "parent_id":created_category["id"]}, path=category_route,cookie=given_cookie)
        call("PUT", 200, {**change, "expected_version":1, "is_visible":True}, path=category_route,cookie=given_cookie)
        _, renamed_category = call("GET",200,path="/api/public/v1/sites/logos/categories/"+created_category_slug)
        self.assertEqual(json.loads(renamed_category)["item"]["slug"],change["slug"])
        drafts = "/api/editor/drafts"
        call("GET", 401, path=drafts)
        call("GET", 403, path=drafts, cookie=given_cookie, source="https://elsewhere.test")
        call("GET", 403, path=drafts, cookie=given_cookie, source=None)
        _, initial_list = call("GET", 200, path=drafts, cookie=given_cookie,
                               source=None, fetch_site="same-origin")
        initial_item = json.loads(initial_list)["items"][0]
        self.assertEqual((initial_item["title"], initial_item["version"]), ("Черновик", 0))
        self.assertEqual(set(initial_item), {"publication_id", "title", "version", "updated_at"})
        media = "/api/editor/media"
        call("GET", 401, path=media)
        call("GET", 403, path=media, cookie=given_cookie, source="https://elsewhere.test")
        call("GET", 403, path=media, cookie=given_cookie, source=None)
        call("GET", 422, path=media + "?before=invalid", cookie=given_cookie)
        call("GET", 422, path=media + "?before=one&before=two", cookie=given_cookie)
        call("DELETE", 405, path=media, cookie=given_cookie)
        _, empty_media = call("GET", 200, path=media, cookie=given_cookie,
                              source=None, fetch_site="same-origin")
        self.assertEqual(json.loads(empty_media), {"items": [], "next_before": None})
        with engine.begin() as conn:
            conn.execute(text("""
                INSERT INTO media_assets(id,storage_key,original_name,extension,mime_type,size_bytes,
                                         sha256,alt_text,is_public,created_at)
                VALUES(:id,:storage,'Иллюстрация.png','png','image/png',12,:sha,'Описание',:public,
                       '2026-01-01T00:00:00+00:00')
            """), [{"id": uid, "storage": f"private-key/{uid}", "sha": "a" * 64, "public": i == 0}
                   for i, uid in enumerate(media_ids)])
        headers, first = call("GET", 200, path=media, cookie=given_cookie)
        self.assertEqual(headers["X-Robots-Tag"], "noindex, nofollow")
        page = json.loads(first)
        self.assertEqual([item["id"] for item in page["items"]], list(map(str, media_ids[:0:-1])))
        self.assertEqual(page["items"][0], {
            "id": str(media_ids[-1]), "name": "Иллюстрация.png", "mime_type": "image/png", "size_bytes": 12,
            "alt_text": "Описание", "is_public": False, "created_at": "2026-01-01T00:00:00+00:00",
            "rights_holder": None, "source_note": None, "metadata_version": 0,
        })
        _, last = call("GET", 200, path=f"{media}?{urlencode({'before': page['next_before']})}",
                       cookie=given_cookie)
        last_page = json.loads(last)
        self.assertIsNone(last_page["next_before"])
        self.assertEqual(len(last_page["items"]), 1)
        self.assertEqual(last_page["items"][0]["id"], str(media_ids[0]))
        self.assertIs(last_page["items"][0]["is_public"], True)
        call("GET", 404, path=f"/api/public/v1/sites/logos/media/{media_ids[-1]}")
        for asset_id in (str(media_ids[0]), str(media_ids[-1]), str(uuid4()), "invalid"):
            media_probe = f"{media}/{asset_id}/preview"
            call("GET", 404, path=media_probe, cookie=given_cookie)
            call("GET", 401, path=media_probe)

        with BytesIO() as raw:
            metadata = PngImagePlugin.PngInfo()
            metadata.add_text("Comment", "synthetic-hidden-marker")
            Image.new("RGBA", (6, 4), (30, 60, 90, 120)).save(raw, "PNG", pnginfo=metadata)
            fixture_png = raw.getvalue()
        with BytesIO() as raw:
            orientation = Image.Exif()
            orientation[274] = 6
            Image.new("RGB", (6, 4), (30, 60, 90)).save(raw, "JPEG", exif=orientation)
            fixture_jpg = raw.getvalue()
        upload = {"Content-Type": "image/png", "X-Logos-Filename": quote("Пример.png")}
        call("POST", 403, path=media, cookie=given_cookie, source=None, raw=fixture_png, extra=upload)
        call("POST", 401, path=media, raw=fixture_png, extra=upload)
        call("POST", 415, path=media, cookie=given_cookie, raw=b"<svg/>",
             extra={**upload, "Content-Type": "image/svg+xml"})
        call("POST", 422, path=media, cookie=given_cookie, raw=fixture_jpg, extra=upload)
        call("POST", 422, path=media, cookie=given_cookie, raw=fixture_png,
             extra={**upload, "X-Logos-Filename": quote("../file.png")})
        call("POST", 413, path=media, cookie=given_cookie, raw=b"0" * (4 * 1024 * 1024 + 1), extra=upload)
        with BytesIO() as raw:
            Image.new("1", (4097, 1)).save(raw, "PNG")
            call("POST", 422, path=media, cookie=given_cookie, raw=raw.getvalue(), extra=upload)
        with engine.connect() as conn:
            self.assertEqual(conn.execute(text("SELECT count(*) FROM media_assets WHERE private_image IS NOT NULL")).scalar_one(), 0)
        variants = [("image/png", "Пример.png", fixture_png, "RGBA", (6, 4)),
                    ("image/jpeg", "Пример.jpg", fixture_jpg, "RGB", (4, 6))]
        for mime, name, fixture, mode, size in variants:
            headers, created_body = call("POST", 201, path=media, cookie=given_cookie, raw=fixture,
                                         extra={"Content-Type": mime, "X-Logos-Filename": quote(name)})
            self.assertEqual(headers["X-Robots-Tag"], "noindex, nofollow")
            created = json.loads(created_body)
            asset_uid = UUID(created["id"])
            upload_ids.append(asset_uid)
            self.assertEqual(set(created), set(page["items"][0]))
            self.assertEqual((created["name"], created["mime_type"], created["is_public"]), (name, mime, False))
            with engine.connect() as conn:
                row = conn.execute(text("SELECT private_image, storage_key, sha256 FROM media_assets WHERE id=:uid"),
                                   {"uid": asset_uid}).one()
            saved_bytes = bytes(row.private_image)
            self.assertEqual(len(saved_bytes), created["size_bytes"])
            self.assertEqual(sha256(saved_bytes).hexdigest(), row.sha256)
            self.assertNotIn(b"synthetic-hidden-marker", saved_bytes)
            with Image.open(BytesIO(saved_bytes)) as image:
                self.assertEqual((image.mode, image.size), (mode, size))
                self.assertEqual(len(image.getexif()), 0)
            media_probe = f"{media}/{asset_uid}/preview"
            call("GET", 401, path=media_probe)
            call("GET", 403, path=media_probe, cookie=given_cookie, source=None)
            call("GET", 403, path=media_probe, cookie=given_cookie, source=None, fetch_site="cross-site")
            call("GET", 403, path=media_probe, cookie=given_cookie, source="https://elsewhere.test",
                 fetch_site="same-origin")
            call("GET", 422, path=media_probe + "?download=1", cookie=given_cookie)
            call("POST", 405, path=media_probe, cookie=given_cookie)
            headers, preview_bytes = call("GET", 200, path=media_probe, cookie=given_cookie,
                                          source=None, fetch_site="same-origin")
            self.assertEqual(preview_bytes, saved_bytes)
            self.assertEqual(headers["Content-Length"], str(len(saved_bytes)))
            self.assertEqual(headers["Content-Type"], mime)
            self.assertEqual(headers["Content-Disposition"], "inline")
            self.assertEqual(headers["Cross-Origin-Resource-Policy"], "same-origin")
            self.assertEqual(headers["X-Robots-Tag"], "noindex, nofollow")
            self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
            self.assertIsNone(headers["ETag"])
            self.assertIsNone(headers["Access-Control-Allow-Origin"])
            for path in (f"/api/public/v1/sites/logos/media/{asset_uid}", f"/static/{row.storage_key}",
                         f"/api/editor/media/{asset_uid}"):
                call("GET", 404, path=path, registered=False)
        _, listed = call("GET", 200, path=media, cookie=given_cookie)
        self.assertEqual({item["id"] for item in json.loads(listed)["items"][:2]}, set(map(str, upload_ids)))
        quota_ids = [uuid4() for _ in range(16)]
        with engine.begin() as conn:
            conn.execute(text("""
                INSERT INTO media_assets(id,storage_key,original_name,extension,mime_type,size_bytes,sha256,private_image)
                VALUES(:id,:key,'Лимит.png','png','image/png',4194304,:sha,
                       decode(repeat('00',4194304),'hex'))
            """), [{"id": uid, "key": f"quota/{uid}", "sha": "a" * 64} for uid in quota_ids])
        try:
            call("POST", 409, path=media, cookie=given_cookie, raw=fixture_png, extra=upload)
        finally:
            with engine.begin() as conn:
                conn.execute(text("DELETE FROM media_assets WHERE id = ANY(:ids)"), {"ids": quota_ids})
        history = f"{draft}/revisions"
        call("GET", 401, path=history)
        call("GET", 403, path=history, cookie=given_cookie, source="https://elsewhere.test")
        call("GET", 403, path=history + "/1", cookie=given_cookie, source=None)
        _, empty = call("GET", 200, path=history, cookie=given_cookie, source=None, fetch_site="same-origin")
        self.assertEqual(json.loads(empty), {"publication_id": str(publication_id), "current_version": 0,
                                            "items": [], "next_before": None})
        call("GET", 404, path=history + "/1", cookie=given_cookie)
        update = {"expected_version": 0, "title": "Новая версия", "content": "Рабочий текст"}
        call("PUT", 403, update, path=draft, cookie=given_cookie, source=None, fetch_site="same-origin")
        call("PUT", 422, {**update, "expected_version": True}, path=draft, cookie=given_cookie)
        call("PUT", 413, {**update, "content": "a" * (1600 * 1024)}, path=draft, cookie=given_cookie)
        _, saved = call("PUT", 200, update, path=draft, cookie=given_cookie)
        self.assertEqual(json.loads(saved), {"publication_id": str(publication_id), "version": 1,
                                            "title": update["title"], "content": update["content"], "published_version":None, "state_version":0, "status":"draft", "category_id":None, "metadata":None})
        _, conflict = call("PUT", 409, {**update, "title": "Устаревшая вкладка"}, path=draft,
                           cookie=given_cookie)
        self.assertEqual(json.loads(conflict)["current_version"], 1)
        _, readback = call("GET", 200, path=draft, cookie=given_cookie)
        self.assertEqual(saved, readback)
        _, noop = call("PUT", 200, {**update, "expected_version": 1}, path=draft, cookie=given_cookie)
        self.assertEqual(saved, noop)
        with Session(engine) as db:
            snapshot = db.execute(text("""
                SELECT version,editor_uid FROM publication_draft_revisions WHERE publication_id=:id
            """), {"id": publication_id}).one()
            self.assertEqual(tuple(snapshot), (1, uid))
        for version in range(2, 23):
            _, saved = call("PUT", 200, {**update, "expected_version": version - 1,
                            "title": f"Версия {version}"}, path=draft, cookie=given_cookie)
            self.assertEqual(json.loads(saved)["version"], version)
        with Session(engine) as db:
            persisted = read_draft(db, publication_id)
        with Session(engine) as db, db.begin():
            db.execute(text("""
                INSERT INTO publications(id,slug,title,content,source_type,is_published,updated_at)
                VALUES(:id,:slug,'Карточка черновика','Скрытый текст списка','article',false,
                       '2020-01-03T00:00:00+00:00'::timestamptz)
            """), [{"id": item, "slug": f"draft-{item}"} for item in other_drafts])
        _, list_page = call("GET", 200, path=drafts, cookie=given_cookie)
        first = json.loads(list_page)
        self.assertEqual(len(first["items"]), 20)
        newest = first["items"][0]
        self.assertEqual((newest["publication_id"], newest["title"], newest["version"]),
                         (str(publication_id), "Версия 22", 22))
        self.assertNotIn("Скрытый текст списка".encode(), list_page)
        self.assertNotIn(str(uid).encode(), list_page)
        cursor = "?" + urlencode({"before": first["next_before"]})
        _, next_list = call("GET", 200, path=drafts + cursor, cookie=given_cookie)
        second = json.loads(next_list)
        self.assertIsNone(second["next_before"])
        self.assertEqual(len(second["items"]), 2)
        ordered_ids = [str(publication_id)] + sorted((str(item) for item in other_drafts), reverse=True)
        self.assertEqual([row["publication_id"] for row in first["items"] + second["items"]], ordered_ids)
        for suffix in ["?before=", "?before=invalid", "?before=" + "a" * 81,
                       "?before=x&before=y", "?other=1"]:
            call("GET", 422, path=drafts + suffix, cookie=given_cookie)
        materials = "/api/editor/materials"
        call("GET", 401, path=materials)
        call("GET", 403, path=materials, cookie=given_cookie, source="https://elsewhere.test")
        for suffix in ("?status=unknown", "?status=all&status=draft", "?before=invalid", "?other=1"):
            call("GET", 422, path=materials + suffix, cookie=given_cookie)
        with engine.begin() as conn:
            conn.execute(text("""
                INSERT INTO publications(id,slug,title,content,source_type,is_published,published_at)
                VALUES(:id,:slug,'Будущий материал','Не выдавать текст','article',true,now()+interval '1 day')
            """), {"id": future_id, "slug": f"future-{future_id}"})
        _, material_rows = call("GET", 200, path=materials, cookie=given_cookie)
        material_rows = json.loads(material_rows)["items"]
        self.assertIn("published", {item["status"] for item in material_rows})
        future = next(item for item in material_rows if item["publication_id"] == str(future_id))
        self.assertEqual((future["status"], future["slug"], future["category_slug"]), ("pending", None, None))
        _, pending = call("GET", 200, path=materials + "?status=pending", cookie=given_cookie)
        self.assertEqual(json.loads(pending), {"items": [future], "next_before": None})
        _, other_rubric = call("GET", 200, path=materials + "?" +
                               urlencode({"status": "pending", "category_id": str(category_id)}), cookie=given_cookie)
        self.assertEqual(json.loads(other_rubric), {"items": [], "next_before": None})
        _, live = call("GET", 200, path=materials + "?status=published", cookie=given_cookie)
        live = json.loads(live)["items"]
        self.assertEqual([item["slug"] for item in live], ["stable-fixture"])
        self.assertTrue(all(item["status"] == "published" for item in live))
        _, material_first = call("GET", 200, path=materials + "?status=draft", cookie=given_cookie)
        first_drafts = json.loads(material_first)
        query = urlencode({"before": first_drafts["next_before"], "status": "draft"})
        _, material_second = call("GET", 200, path=materials + "?" + query, cookie=given_cookie)
        material_drafts = first_drafts["items"] + json.loads(material_second)["items"]
        self.assertEqual([row["publication_id"] for row in material_drafts], ordered_ids)
        for row in material_drafts:
            self.assertEqual(set(row), {"publication_id", "title", "version", "updated_at", "status", "slug", "category_slug", "published_version", "state_version"})
            self.assertEqual((row["status"], row["slug"], row["category_slug"]), ("draft", None, None))
        with engine.begin() as conn:
            conn.execute(text("UPDATE publications SET category_id=:category,draft_category_id=:category WHERE id = ANY(:ids)"),
                         {"category": category_id, "ids": other_drafts})
        scope = {"status": "draft", "category_id": str(category_id)}
        _, scoped = call("GET", 200, path=materials + "?" + urlencode(scope), cookie=given_cookie)
        scoped = json.loads(scoped)
        self.assertEqual(len(scoped["items"]), 20)
        self.assertIsNotNone(scoped["next_before"])
        _, remaining = call("GET", 200, path=materials + "?" +
                            urlencode({**scope, "before": scoped["next_before"]}), cookie=given_cookie)
        remaining = json.loads(remaining)
        self.assertIsNone(remaining["next_before"])
        self.assertEqual([row["publication_id"] for row in scoped["items"] + remaining["items"]],
                         sorted((str(item) for item in other_drafts), reverse=True))
        _, parent_only = call("GET", 200, path=materials + "?" +
                              urlencode({**scope, "category_id": str(parent_id)}), cookie=given_cookie)
        self.assertEqual(json.loads(parent_only), {"items": [], "next_before": None})
        exact_query = "?" + urlencode({"publication_id": ordered_ids[-1]})
        call("GET", 401, path=materials + exact_query)
        headers, exact = call("GET", 200, path=materials + exact_query, cookie=given_cookie)
        self.assertIn("no-store", headers.get("Cache-Control", ""))
        self.assertEqual(json.loads(exact), {"items": [material_drafts[-1]], "next_before": None})
        _, exact_future = call("GET", 200, path=materials + "?publication_id=" + str(future_id),
                               cookie=given_cookie)
        self.assertEqual(json.loads(exact_future), {"items": [future], "next_before": None})
        _, missing = call("GET", 200, path=materials + "?publication_id=" + str(uuid4()),
                          cookie=given_cookie)
        self.assertEqual(json.loads(missing), {"items": [], "next_before": None})
        for suffix in ("?publication_id=bad", exact_query + "&status=all",
                       exact_query + "&publication_id=" + ordered_ids[0]):
            call("GET", 422, path=materials + suffix, cookie=given_cookie)
        for suffix in ("?category_id=", "?category_id=bad",
                       f"?category_id={category_id}&category_id={parent_id}"):
            call("GET", 422, path=materials + suffix, cookie=given_cookie)
        # File-explorer scope uses working primary category BEFORE cursor/limit.
        # The legacy whole-list and secondary membership contract stays exact.
        direct = {"scope": "direct", "status": "draft", "category_id": str(category_id)}
        _, direct_first = call("GET", 200, path=materials + "?" + urlencode(direct), cookie=given_cookie)
        direct_first = json.loads(direct_first)
        self.assertEqual(len(direct_first["items"]), 20)
        self.assertTrue(all(row["category_id"] == str(category_id) for row in direct_first["items"]))
        _, direct_next = call("GET", 200, path=materials + "?" + urlencode({**direct, "before": direct_first["next_before"]}), cookie=given_cookie)
        direct_next = json.loads(direct_next)
        self.assertIsNone(direct_next["next_before"])
        self.assertEqual([row["publication_id"] for row in direct_first["items"] + direct_next["items"]], sorted(map(str, other_drafts), reverse=True))
        _, true_root = call("GET", 200, path=materials + "?scope=direct&status=draft", cookie=given_cookie)
        root_rows = json.loads(true_root)
        self.assertEqual([row["publication_id"] for row in root_rows["items"]], [str(publication_id)])
        self.assertEqual(root_rows["items"][0]["category_id"], None)
        self.assertIsNone(root_rows["next_before"])
        _, true_pending = call("GET", 200, path=materials + "?scope=direct&status=pending", cookie=given_cookie)
        self.assertEqual(json.loads(true_pending), {"items": [{**future, "category_id": None}], "next_before": None})
        assigned = other_drafts[0]
        with engine.begin() as conn:
            # Current working primary can differ from public slug/category and secondary tags.
            conn.execute(text("UPDATE publications SET category_id=:public,draft_category_id=:parent,editorial_metadata=CAST(:meta AS jsonb) WHERE id=:id"),
                         {"public": category_id, "parent": parent_id, "meta": json.dumps({"additional_category_ids": [str(category_id)]}), "id": assigned})
        _, legacy_secondary = call("GET", 200, path=materials + "?" + urlencode(scope), cookie=given_cookie)
        legacy_secondary = json.loads(legacy_secondary)
        _, legacy_next = call("GET", 200, path=materials + "?" + urlencode({**scope, "before": legacy_secondary["next_before"]}), cookie=given_cookie)
        self.assertIn(str(assigned), [r["publication_id"] for r in legacy_secondary["items"] + json.loads(legacy_next)["items"]])
        self.assertTrue(all("category_id" not in r for r in legacy_secondary["items"]))
        _, direct_child = call("GET", 200, path=materials + "?" + urlencode(direct), cookie=given_cookie)
        self.assertEqual(len(json.loads(direct_child)["items"]), 20)
        self.assertNotIn(str(assigned), [r["publication_id"] for r in json.loads(direct_child)["items"]])
        _, own_parent = call("GET", 200, path=materials + "?" + urlencode({**direct, "category_id": str(parent_id)}), cookie=given_cookie)
        self.assertEqual([(r["publication_id"], r["category_id"]) for r in json.loads(own_parent)["items"]], [(str(assigned), str(parent_id))])
        # An own-only author sees only their current primary category rows, never another owner's.
        with engine.begin() as conn:
            old_role = conn.scalar(text("SELECT editor_role FROM editor_grants WHERE user_uid=:id"), {"id": uid})
            conn.execute(text("UPDATE editor_grants SET editor_role='author' WHERE user_uid=:id"), {"id": uid})
            conn.execute(text("UPDATE publications SET owner_uid=:owner WHERE id=:id"), {"owner": uid, "id": assigned})
        try:
            _, owner_parent = call("GET", 200, path=materials + "?" + urlencode({**direct, "category_id": str(parent_id)}), cookie=given_cookie)
            self.assertEqual([r["publication_id"] for r in json.loads(owner_parent)["items"]], [str(assigned)])
            _, owner_root = call("GET", 200, path=materials + "?scope=direct&status=draft", cookie=given_cookie)
            self.assertEqual(json.loads(owner_root), {"items": [], "next_before": None})
        finally:
            with engine.begin() as conn:
                conn.execute(text("UPDATE editor_grants SET editor_role=:role WHERE user_uid=:id"), {"role": old_role, "id": uid})
                conn.execute(text("UPDATE publications SET owner_uid=NULL,draft_category_id=:category,editorial_metadata=NULL WHERE id=:id"), {"category": category_id, "id": assigned})
        for suffix in ("?scope=", "?scope=descendants", "?scope=direct&scope=direct", exact_query + "&scope=direct"):
            call("GET", 422, path=materials + suffix, cookie=given_cookie)
        call("GET", 401, path=materials + "?scope=direct")
        call("GET", 403, path=materials + "?scope=direct", cookie=given_cookie, source="https://elsewhere.test")
        _, history_page = call("GET", 200, path=history, cookie=given_cookie)
        page = json.loads(history_page)
        self.assertEqual(page["publication_id"], str(publication_id))
        self.assertEqual(page["current_version"], 22)
        self.assertEqual([v["version"] for v in page["items"]], list(range(22, 2, -1)))
        self.assertEqual(page["next_before"], 3)
        self.assertEqual(set(page["items"][0]), {"version", "title", "created_at"})
        self.assertIsNotNone(datetime.fromisoformat(page["items"][0]["created_at"]).tzinfo)
        _, older = call("GET", 200, path=history + "?before=3", cookie=given_cookie)
        self.assertEqual([v["version"] for v in json.loads(older)["items"]], [2, 1])
        self.assertIsNone(json.loads(older)["next_before"])
        _, detail = call("GET", 200, path=history + "/1", cookie=given_cookie)
        old = json.loads(detail)
        self.assertEqual(set(old), {"publication_id", "version", "title", "content", "created_at", "metadata"})
        self.assertEqual((old["version"], old["title"], old["content"]),
                         (1, update["title"], update["content"]))
        for suffix in ["?before=0", "?before=2147483648", "?before=1&before=2", "?other=1", "/0", "/x"]:
            call("GET", 422, path=history + suffix, cookie=given_cookie)
        call("GET", 404, path=history + "/23", cookie=given_cookie)
        call("GET", 404, path=f"/api/editor/drafts/{uuid4()}/revisions", cookie=given_cookie)
        with Session(engine) as db:
            self.assertEqual(read_draft(db, publication_id), persisted)
            self.assertEqual(db.execute(text("""
                SELECT count(*) FROM publication_draft_revisions WHERE publication_id=:id
            """), {"id": publication_id}).scalar_one(), 22)
        call("GET", 404, path=f"/api/editor/drafts/{uuid4()}", cookie=given_cookie)
        public = f"/api/public/v1/sites/logos/publications/draft-{publication_id}"
        publish = f"{draft}/publish"
        reviewed = {"expected_version": 22}
        call("POST", 401, reviewed, path=publish)
        call("POST", 403, reviewed, path=publish, cookie=given_cookie, source=None)
        call("POST", 422, {"expected_version": True}, path=publish, cookie=given_cookie)
        _, stale = call("POST", 409, {"expected_version": 0}, path=publish, cookie=given_cookie)
        self.assertEqual(json.loads(stale)["current_version"], 22)
        call("GET", 404, path=public)
        _, published = call("POST", 200, reviewed, path=publish, cookie=given_cookie)
        self.assertEqual(json.loads(published), {"publication_id": str(publication_id), "version": 22, "published_version":22, "state_version":1, "status":"published", "category_id":None, "metadata":None})
        _, public_data = call("GET", 200, path=public)
        public_item = json.loads(public_data)["item"]
        self.assertEqual((public_item["title"], public_item["content"]), (persisted.title, persisted.content))
        _, reopened = call("GET", 200, path=draft, cookie=given_cookie)
        self.assertEqual(json.loads(reopened)["published_version"],22)
        _, published_list = call("GET", 200, path=drafts, cookie=given_cookie)
        self.assertNotIn(str(publication_id).encode(), published_list)
        with Session(engine) as db, db.begin():
            self.assertEqual(db.execute(text("DELETE FROM publications WHERE id = ANY(:ids)"),
                                        {"ids": other_drafts}).rowcount, len(other_drafts))
        _, empty_list = call("GET", 200, path=drafts, cookie=given_cookie)
        self.assertEqual(json.loads(empty_list), {"items": [], "next_before": None})
        call("GET", 200, path=history, cookie=given_cookie)
        call("GET", 200, path=history + "/1", cookie=given_cookie)
        create = {"slug": new_slug, "title": "  Новый материал  ", "category_id": str(category_id)}
        _, categories = call("GET", 200, path="/api/public/v1/sites/logos/categories")
        child = next(c for c in json.loads(categories)["items"] if c["id"] == str(category_id))
        self.assertEqual(child["parent_id"], str(parent_id))
        call("POST", 401, create, path=drafts)
        call("POST", 403, create, path=drafts, cookie=given_cookie, source=None)
        call("POST", 403, create, path=drafts, cookie=given_cookie, source="https://elsewhere.test")
        for invalid in [{"title": " "}, {"title": False}, {"slug": "bad/path"},
                        {"slug": "UPPER"}, {"is_published": True}, {"title": "ф" * 256},
                        {"category_id": True}, {"category_id": "not-a-uuid"}, {"category_id": str(uuid4())}]:
            call("POST", 422, {**create, **invalid}, path=drafts, cookie=given_cookie)
        call("POST", 413, {**create, "title": "x" * 4100}, path=drafts, cookie=given_cookie)
        call("POST", 409, {**create, "slug": "stable-fixture"}, path=drafts, cookie=given_cookie)
        _, created = call("POST", 201, create, path=drafts, cookie=given_cookie)
        fresh = json.loads(created)
        self.assertEqual(set(fresh), {"publication_id", "version"})
        self.assertEqual(fresh["version"], 0)
        new_draft = f"{drafts}/{fresh['publication_id']}"
        call("POST", 409, {**create, "title": "Не перезаписывать", "category_id": None},
             path=drafts, cookie=given_cookie)
        _, fresh_state = call("GET", 200, path=new_draft, cookie=given_cookie)
        self.assertEqual(json.loads(fresh_state), {**fresh, "title": "Новый материал", "content": "", "published_version":None, "state_version":0, "status":"draft", "category_id":str(category_id), "metadata":None})
        preview = new_draft + "?view=preview"
        call("GET", 401, path=preview)
        call("GET", 403, path=preview, cookie=given_cookie, source="https://elsewhere.test")
        call("GET", 422, path=preview + "&view=preview", cookie=given_cookie)
        call("GET", 422, path=new_draft + "?view=other", cookie=given_cookie)
        preview_headers, empty_preview = call("GET", 200, path=preview, cookie=given_cookie)
        self.assertEqual(preview_headers["X-Robots-Tag"], "noindex, nofollow")
        self.assertEqual(json.loads(empty_preview), {**fresh, "title": "Новый материал", "html": "", "published_version":None, "state_version":0, "status":"draft", "category_id":str(category_id), "metadata":None,
            "readability":{"publication_id":fresh["publication_id"],"version":0,"state_version":0,"policy":"v1","target_words":350,"warning_words":500,"review_words":600,
                "prose_words":0,"visuals":0,"visual_kinds":{},"max_visual_gap":0,"long_paragraphs":0,"requires_review":False,"issues":[]}})
        _, fresh_list = call("GET", 200, path=drafts, cookie=given_cookie)
        self.assertEqual([item["publication_id"] for item in json.loads(fresh_list)["items"]],
                         [fresh["publication_id"]])
        fresh_public = f"/api/public/v1/sites/logos/publications/{new_slug}"
        call("GET", 404, path=fresh_public)
        call("POST", 422, {"expected_version": 0}, path=new_draft + "/publish", cookie=given_cookie)
        passive_prose = '<h2>Проверка</h2><p>Текст &amp; <em>выделение</em>.</p>'
        navigation_source = (
            '<h3 id="chapter" class="ignored">Глава</h3><h3 id="chapter">Повтор</h3>'
            '<p><a href="#chapter">К главе</a> <a href="/catalog/history/second" target="_blank">Другая статья</a>'
            ' <a href="https://elsewhere.test/">Внешняя</a> <a href="/editor">Не статья</a>'
            ' <a href="/catalog/history/second?draft=true">С параметрами</a>'
            ' <a href="/catalog/history/second" href="#chapter">Два адреса</a></p>'
        )
        navigation_reading = (
            '<h3 id="logos-section-chapter">Глава</h3><h3>Повтор</h3>'
            '<p><a href="#logos-section-chapter">К главе</a> <a href="/catalog/history/second">Другая статья</a>'
            ' Внешняя Не статья С параметрами Два адреса</p>'
        )
        flow_rows = '<li><strong>Первый</strong><p>Текст &amp; детали</p></li><li><strong>Второй</strong></li>'
        block_html = ('<table data-logos-block="table"><thead><tr><th>Этап</th></tr></thead>'
                      '<tbody><tr><td>Разбор</td></tr></tbody></table>'
                      '<blockquote data-logos-block="callout"><strong>Важно</strong><p>Деталь</p></blockquote>')
        source_markup = ('<h2 class="editor-only">Проверка</h2><p>Текст &amp; <em>выделение</em>.</p>'
                         '<ol data-logos-block="flow" class="not-public">' + flow_rows + '</ol>'
                         '<ol data-logos-block="other"><li>Обычный список</li></ol>'
                         + block_html.replace('<th>', '<th class="private-style">') + navigation_source)
        _, saved_new = call("PUT", 200, {"expected_version": 0, "title": "Новый материал",
                                        "content": source_markup}, path=new_draft, cookie=given_cookie)
        self.assertEqual(json.loads(saved_new)["version"], 1)
        _, saved_preview = call("GET", 200, path=preview, cookie=given_cookie, source=None, fetch_site="same-origin")
        passive = json.loads(saved_preview)
        self.assertEqual(passive, {**fresh, "version": 1, "title": "Новый материал", "published_version":None, "state_version":0, "status":"draft", "category_id":str(category_id), "metadata":None,
                                   "html": passive_prose + '<ol data-logos-block="flow" role="list">'
                                           + flow_rows + "</ol><ol><li>Обычный список</li></ol>" + block_html + navigation_reading,
                                   "readability":{"publication_id":fresh["publication_id"],"version":1,"state_version":0,"policy":"v1","target_words":350,"warning_words":500,"review_words":600,
                                      "prose_words":20,"visuals":2,"visual_kinds":{"flow":1,"callout":1},"max_visual_gap":13,"long_paragraphs":0,"requires_review":False,"issues":[]}})
        call("GET", 404, path=fresh_public)
        with Session(engine) as db:
            row = db.execute(text("""
                SELECT count(*), bool_or(is_published), max(published_at), max(draft_version)
                FROM publications WHERE slug=:slug
            """), {"slug": new_slug}).one()
            self.assertEqual(tuple(row), (1, False, None, 1))
            self.assertEqual(db.execute(text("SELECT category_id FROM publications WHERE slug=:slug"),
                                        {"slug": new_slug}).scalar_one(), category_id)
        call("POST", 200, {"expected_version": 1}, path=new_draft + "/publish", cookie=given_cookie)
        _, assigned_public = call("GET", 200, path=fresh_public)
        self.assertEqual(json.loads(assigned_public)["item"]["category"], child)
        self.assertEqual(json.loads(assigned_public)["item"]["content"], passive["html"])
        call("GET", 200, path=preview, cookie=given_cookie)

        _, attached = call("POST", 201, {**create, "slug": attachment_slug}, path=drafts, cookie=given_cookie)
        attached_uid = json.loads(attached)["publication_id"]
        with_media = f"{drafts}/{attached_uid}"
        with_media_preview = with_media + "?view=preview"
        with_media_public = f"/api/public/v1/sites/logos/publications/{attachment_slug}"
        attach_publish = with_media + "/publish"
        saved_id = upload_ids[0]
        marker = f'<img data-logos-editor-image="{saved_id}" alt="Файл &quot;А&quot; &amp; Б" src="/ignored.png">'
        caption = '<figcaption>Рис. 2. Подпись &lt;2&gt; &amp; примечание.</figcaption>'
        figure = '<figure title="Служебное название">' + marker + caption + '</figure>'
        linked = {"expected_version": 0, "title": "С картинкой", "content": "<p>Текст</p>" + figure}
        for invalid in (
            marker.replace(str(saved_id), str(media_ids[0])),
            marker.replace(str(saved_id), str(media_ids[-1])),
            marker.replace(str(saved_id), str(uuid4())),
            marker.replace(str(saved_id), "not-a-uuid"),
            f'<img data-logos-editor-image="{saved_id}">',
            marker * 49,
        ):
            call("PUT", 422, {**linked, "content": invalid}, path=with_media, cookie=given_cookie)
        call("PUT", 403, linked, path=with_media, cookie=given_cookie, source="https://elsewhere.test")
        call("PUT", 401, linked, path=with_media)
        _, linked_response = call("PUT", 200, linked, path=with_media, cookie=given_cookie)
        self.assertEqual(json.loads(linked_response)["version"], 1)
        call("PUT", 409, linked, path=with_media, cookie=given_cookie)
        call("GET", 401, path=with_media_preview)
        preview_headers, private_html = call("GET", 200, path=with_media_preview, cookie=given_cookie,
                                             source=None, fetch_site="same-origin")
        self.assertEqual(preview_headers["X-Robots-Tag"], "noindex, nofollow")
        self.assertEqual(json.loads(private_html)["html"], '<p>Текст</p><figure>' +
                         f'<img src="/api/editor/media/{saved_id}/preview" alt="Файл &quot;А&quot; &amp; Б" loading="lazy">' +
                         caption + '</figure>')
        call("GET", 200, path=f"{media}/{saved_id}/preview", cookie=given_cookie,
             source=None, fetch_site="same-origin")
        _, block_pub = call("POST", 422, {"expected_version": 1},
                            path=attach_publish, cookie=given_cookie)
        self.assertIn("Подтвердите публикацию иллюстраций".encode(), json.dumps(json.loads(block_pub),ensure_ascii=False).encode())
        call("GET", 404, path=with_media_public)
        _, revision = call("GET", 200, path=with_media + "/revisions/1", cookie=given_cookie)
        self.assertEqual(json.loads(revision)["content"], "<p>Текст</p>" + figure)
        # Одна версия сохраняет длинный UTF-8 текст и все вставки; история
        # восстанавливается тем же versioned PUT, что используется в редакторе.
        prefix = "<p>Начало</p>" + marker * 48 + "<p>"
        remaining = 512 * 1024 - len((prefix + "</p>").encode("utf-8"))
        long_content = prefix + "я" * (remaining // 2) + "x" * (remaining % 2) + "</p>"
        self.assertEqual(len(long_content.encode("utf-8")), 512 * 1024)
        _, large = call("PUT", 200, {**linked, "expected_version": 1, "content": long_content},
                        path=with_media, cookie=given_cookie)
        self.assertEqual(json.loads(large)["version"], 2)
        _, long_preview = call("GET", 200, path=with_media_preview, cookie=given_cookie)
        self.assertEqual(json.loads(long_preview)["html"].count(f"/api/editor/media/{saved_id}/preview"), 48)
        for rejected in (long_content + "x", marker * 49):
            call("PUT", 422, {**linked, "expected_version": 2, "content": rejected},
                 path=with_media, cookie=given_cookie)
        _, kept = call("GET", 200, path=with_media, cookie=given_cookie)
        self.assertEqual(kept, large)
        _, removed = call("PUT", 200, {**linked, "expected_version": 2, "content": "<p>Текст</p>"},
                          path=with_media, cookie=given_cookie)
        self.assertEqual(json.loads(removed)["version"], 3)
        _, prior = call("GET", 200, path=with_media + "/revisions/2", cookie=given_cookie)
        prior = json.loads(prior)
        self.assertEqual(prior["content"], long_content)
        _, restored = call("PUT", 200, {"expected_version": 3, "title": prior["title"], "content": prior["content"]},
                           path=with_media, cookie=given_cookie)
        self.assertEqual(json.loads(restored)["version"], 4)
        self.assertEqual(json.loads(restored)["content"], long_content)
        call("GET", 404, path=with_media_public)
        _, removed_again = call("PUT", 200, {**linked, "expected_version": 4, "content": "<p>Текст</p>"},
                                path=with_media, cookie=given_cookie)
        self.assertEqual(json.loads(removed_again)["version"], 5)
        _, empty_image = call("GET", 200, path=with_media_preview, cookie=given_cookie)
        self.assertEqual(json.loads(empty_image)["html"], "<p>Текст</p>")
        call("POST", 200, {"expected_version": 5}, path=attach_publish, cookie=given_cookie)
        _, visible = call("GET", 200, path=with_media_public)
        self.assertEqual(json.loads(visible)["item"]["content"], "<p>Текст</p>")
        call("GET", 404, path=f"/api/public/v1/sites/logos/media/{saved_id}")

        with Session(engine) as db:
            timestamp = db.execute(text("SELECT published_at FROM publications WHERE id=:id"),
                                   {"id": publication_id}).scalar_one()
        self.assertIsNotNone(timestamp)
        call("POST", 409, reviewed, path=publish, cookie=given_cookie)
        call("POST", 200, {**reviewed,"expected_state_version":1}, path=publish, cookie=given_cookie)
        with Session(engine) as db:
            same_time = db.execute(text("SELECT published_at FROM publications WHERE id=:id"),
                                   {"id": publication_id}).scalar_one()
            self.assertEqual(same_time, timestamp)
            self.assertEqual(db.execute(text("""
                SELECT count(*) FROM publication_draft_revisions WHERE publication_id=:id
            """), {"id": publication_id}).scalar_one(), 22)
        # Public v22 remains unchanged while v23 is drafted. State mutations carry both versions.
        lifecycle = draft + "/lifecycle"
        _, changed = call("PUT", 200, {"expected_version":22,"title":"Редакция 23","content":"<p>Новый текст</p>"}, path=draft,cookie=given_cookie)
        self.assertEqual((json.loads(changed)["version"],json.loads(changed)["published_version"]),(23,22))
        _, still_public = call("GET",200,path=public)
        self.assertEqual(json.loads(still_public)["item"]["title"],persisted.title)
        call("POST",409,{"expected_version":23,"expected_state_version":0},path=publish,cookie=given_cookie)
        call("POST",200,{"expected_version":23,"expected_state_version":1},path=publish,cookie=given_cookie)
        _, now_public = call("GET",200,path=public)
        self.assertEqual(json.loads(now_public)["item"]["title"],"Редакция 23")
        _, ledger = call("GET",200,path=draft+"/published-revisions",cookie=given_cookie)
        self.assertEqual([x["version"] for x in json.loads(ledger)["items"]],[23,22])
        withdraw={"operation":"withdraw","expected_version":23,"expected_state_version":2}
        call("POST",401,withdraw,path=lifecycle)
        call("POST",403,withdraw,path=lifecycle,cookie=given_cookie,source="https://elsewhere.test")
        call("POST",200,withdraw,path=lifecycle,cookie=given_cookie)
        call("GET",404,path=public)
        call("POST",409,withdraw,path=lifecycle,cookie=given_cookie)
        call("POST",200,{"operation":"archive","expected_version":23,"expected_state_version":3},path=lifecycle,cookie=given_cookie)
        call("PUT",422,{"expected_version":23,"title":"Нельзя изменить архив","content":"Текст"},path=draft,cookie=given_cookie)
        call("POST",200,{"operation":"unarchive","expected_version":23,"expected_state_version":4},path=lifecycle,cookie=given_cookie)
        _, restored_draft=call("POST",200,{"operation":"restore_version","expected_version":23,"expected_state_version":5,"version":22},path=lifecycle,cookie=given_cookie)
        self.assertEqual((json.loads(restored_draft)["version"],json.loads(restored_draft)["title"]),(24,persisted.title))
        call("GET",404,path=public)
        call("POST",200,{"expected_version":24,"expected_state_version":5},path=publish,cookie=given_cookie)
        _, restored_public=call("GET",200,path=public)
        self.assertEqual(json.loads(restored_public)["item"]["title"],persisted.title)
        # Move the working version to a category without changing the existing public URL or rubric until publish.
        _, category_draft = call("POST",200,{"operation":"category","expected_version":24,"expected_state_version":6,"category_id":str(category_id)},path=lifecycle,cookie=given_cookie)
        self.assertEqual((json.loads(category_draft)["version"],json.loads(category_draft)["category_id"]),(25,str(category_id)))
        _, old_public = call("GET",200,path=public)
        self.assertIsNone(json.loads(old_public)["item"]["category"])
        call("POST",200,{"expected_version":25,"expected_state_version":6},path=publish,cookie=given_cookie)
        _, new_public = call("GET",200,path=public)
        self.assertEqual(json.loads(new_public)["item"]["category"]["id"],str(category_id))
        # Search is database-wide and excludes newer private revisions.
        public_search = "/api/public/v1/sites/logos/publications?"
        _, search_rows = call("GET",200,path=public_search+urlencode({"q":"Fixture only","limit":100}))
        self.assertIn("stable-fixture",[item["slug"] for item in json.loads(search_rows)["items"]])
        call("PUT",200,{"expected_version":25,"title":"Закрытоматериал","content":"<p>Исключительный поиск</p>"},path=draft,cookie=given_cookie)
        _, private_search = call("GET",200,path=public_search+urlencode({"q":"Закрытоматериал"}))
        self.assertEqual(json.loads(private_search)["pagination"]["total"],0)
        call("GET",400,path=public_search+urlencode({"q":"x "*100}))
        # Unclassified materials remain available through the all-publications API.
        _, all_page=call("GET",200,path="/api/public/v1/sites/logos/publications?limit=100")
        self.assertIn("stable-fixture",[item["slug"] for item in json.loads(all_page)["items"]])
        call("DELETE", 403, source="https://elsewhere.test", cookie=given_cookie)
        revoked, _ = call("DELETE", 204, cookie=given_cookie)
        call("POST", 401, category_payload, path=category_path, cookie=given_cookie)
        call("GET", 401, path=media, cookie=given_cookie)
        call("POST", 401, path=media, cookie=given_cookie, raw=fixture_png, extra=upload)
        call("GET", 401, path=media_probe, cookie=given_cookie)
        call("GET", 401, path=preview, cookie=given_cookie)
        self.assertIn("Max-Age=0", revoked["Set-Cookie"])
        with Session(engine) as db, self.assertRaises(EditorAccessDenied):
            resolve_editor(db, editor.value)
        call("GET", 401, path=draft, cookie=given_cookie)
        call("GET", 401, path=drafts, cookie=given_cookie)
        call("GET", 401, path=history, cookie=given_cookie)
        call("GET", 401, path=history + "/1", cookie=given_cookie)
        call("POST", 401, reviewed, path=publish, cookie=given_cookie)
        call("POST", 401, {**create, "slug": denied_slug}, path=drafts, cookie=given_cookie)
        with Session(engine) as db:
            self.assertEqual(db.execute(text("SELECT count(*) FROM publications WHERE slug=:slug"),
                                        {"slug": denied_slug}).scalar_one(), 0)
        call("DELETE", 204, cookie=given_cookie)
        # Пароль и QR работают поверх той же сессии, ключ остаётся резервом.
        credentials = {"login": f"editor-{uid.hex}", "password": "stand-only-test-passphrase"}
        with Session(engine) as db, db.begin():
            set_editor_password(db, uid, credentials["login"], credentials["password"])
        password_path = "/api/editor/session/password"
        call("POST", 401, {**credentials, "password": "incorrect"}, path=password_path)
        phone_headers, _ = call("POST", 204, credentials, path=password_path)
        phone_cookie = SimpleCookie(phone_headers["Set-Cookie"])["__Secure-logos-editor"]
        phone = f"{phone_cookie.key}={phone_cookie.value}"
        qr_path = "/api/editor/session/qr"
        qr_headers, raw_qr = call("POST", 201, {}, path=qr_path)
        qr = json.loads(raw_qr)
        payload = {"id": qr["id"]}
        browser_cookie = SimpleCookie(qr_headers["Set-Cookie"])["__Secure-logos-qr"]
        self.assertTrue(browser_cookie["secure"] and browser_cookie["httponly"])
        self.assertEqual(browser_cookie["path"], qr_path)
        self.assertEqual(browser_cookie["samesite"].lower(), "strict")
        self.assertEqual(browser_cookie["max-age"], "180")
        self.assertNotIn(browser_cookie.value, str(qr))
        self.assertTrue(qr["image"].startswith("data:image/svg+xml;base64,"))
        browser = f"{browser_cookie.key}={browser_cookie.value}"
        call("POST", 202, payload, path=qr_path + "/finish", cookie=browser)
        call("POST", 401, payload, path=qr_path + "/approve")
        call("POST", 403, payload, path=qr_path + "/approve", cookie=phone, source="https://outside.invalid")
        _, preview_data = call("POST", 200, payload, path=qr_path + "/preview", cookie=phone)
        self.assertEqual(json.loads(preview_data), {"code": qr["code"]})
        call("POST", 204, payload, path=qr_path + "/approve", cookie=phone)
        call("POST", 401, payload, path=qr_path + "/finish", cookie=phone)
        finished, _ = call("POST", 204, payload, path=qr_path + "/finish", cookie=browser)
        desktop = SimpleCookie("; ".join(finished.get_all("Set-Cookie")))["__Secure-logos-editor"]
        self.assertNotEqual(desktop.value, phone_cookie.value)
        with Session(engine) as db:
            self.assertEqual(resolve_editor(db, desktop.value), uid)
        call("POST", 410, payload, path=qr_path + "/finish", cookie=browser)
        for _ in range(3):  # Всего восемь запросов входа с этого адреса, два из них по паролю.
            call("POST", 401, {"access_key": "test-key-not-issued"})
        limited, _ = call("POST", 429, {"access_key": key})
        self.assertGreater(int(limited["Retry-After"]), 0)
        self.assertIsNone(limited["Set-Cookie"])
        log = Path(os.environ["LOGOS_EDITOR_TEST_LOG"]).read_text()
        self.assertNotIn(key, log)
        self.assertNotIn(editor.value, log)
        self.assertNotIn(credentials["password"], log)
        self.assertNotIn(browser_cookie.value, log)


@skipUnless(_DSN and os.getenv("LOGOS_EDITOR_TEST_HTTPS"), "Требуется запущенный HTTPS-стенд")
class InitialDraftHTTPContract(TestCase):
    """The real editor API must atomically save the first content and replay safely."""

    def setUp(self):
        import ssl
        from urllib.parse import urlsplit
        self.origin = os.environ["LOGOS_EDITOR_TEST_HTTPS"]
        target = make_url(_DSN)
        self.assertEqual((target.host, urlsplit(self.origin).hostname, urlsplit(self.origin).scheme),
                         ("127.0.0.1", "127.0.0.1", "https"))
        self.assertTrue(target.database.endswith("_test"))
        self.context = ssl.create_default_context(cafile=os.environ["LOGOS_EDITOR_TEST_CERT"])
        self.engine = create_engine(target, connect_args={"options": "-c statement_timeout=5000"})
        self.addCleanup(self.engine.dispose)
        self.users, self.tokens, self.authors, self.assets = {}, {}, [], []
        self.category = uuid4()
        self.addCleanup(self._cleanup)
        with Session(self.engine) as db, db.begin():
            db.execute(text("INSERT INTO categories(id,slug,title) VALUES(:id,:slug,'Рубрика первого сохранения')"),
                       {"id": self.category, "slug": f"initial-{self.category}"})
            for name, role in [("owner", "editor"), ("other", "editor"), ("author", "author"), ("corrector", "corrector")]:
                uid = uuid4()
                self.users[name] = uid
                db.execute(text("""INSERT INTO users(uid,phone,email,password,firstname,surname,patronymic,monc,
                    holy_orders,role,user_image,status,register_date,is_deleted)
                    VALUES(:id,:unique,:email,'fixture-only','Тест','Редактор','Тест',false,false,
                    999,'fixture','offline',now(),false)"""), {"id": uid, "unique": str(uid), "email": f"{uid}@example.test"})
                db.execute(text("INSERT INTO editor_grants(user_uid,editor_role) VALUES(:id,:role)"), {"id": uid, "role": role})
                self.tokens[name] = issue_after_verified_login(db, uid)

    def _cleanup(self):
        with self.engine.begin() as conn:
            if self.users:
                conn.execute(text("DELETE FROM publications WHERE owner_uid=ANY(:ids)"), {"ids": list(self.users.values())})
            if self.authors:
                conn.execute(text("DELETE FROM editorial_authors WHERE id=ANY(:ids)"), {"ids": self.authors})
            if self.assets:
                conn.execute(text("DELETE FROM media_assets WHERE id=ANY(:ids)"), {"ids": self.assets})
            conn.execute(text("DELETE FROM categories WHERE id=:id"), {"id": self.category})
            if self.users:
                conn.execute(text("DELETE FROM users WHERE uid=ANY(:ids)"), {"ids": list(self.users.values())})

    def call(self, method, path, status, payload=None, *, actor="owner", origin=None):
        import json
        from urllib.error import HTTPError
        from urllib.request import Request, urlopen
        headers = {"Origin": self.origin if origin is None else origin, "Sec-Fetch-Site": "same-origin"}
        if actor is not None:
            headers["Cookie"] = "__Secure-logos-editor=" + self.tokens[actor]
        data = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(payload, ensure_ascii=False).encode()
        try:
            response = urlopen(Request(self.origin + "/api/editor" + path, method=method, headers=headers, data=data),
                               context=self.context, timeout=8)
        except HTTPError as exc:
            response = exc
        with response:
            body = response.read()
            self.assertIn(response.status, status if isinstance(status, tuple) else (status,), body[:300])
            self.assertEqual(response.headers.get("Cache-Control"), "no-store")
            self.assertNotIn(b"creation_request_hash", body)
            result = json.loads(body) if body else None
            return response.status, result

    def payload(self, **fields):
        uid = uuid4()
        return {"uid": str(uid), "slug": f"initial-{uid}", "title": "  Первый материал  ",
                "content": "<p>Полный текст первого сохранения.</p>", **fields}

    def rows(self):
        with self.engine.connect() as conn:
            return conn.execute(text("""SELECT p.id,p.slug,p.owner_uid,p.draft_version,p.creation_request_hash,
                count(r.version) AS revisions FROM publications p LEFT JOIN publication_draft_revisions r
                ON p.id=r.publication_id WHERE p.owner_uid=ANY(:ids) GROUP BY p.id ORDER BY p.id"""),
                                {"ids": list(self.users.values())}).all()

    def conflict(self, payload, *, actor="owner"):
        _, result = self.call("POST", "/drafts", 409, payload, actor=actor)
        self.assertEqual(result, {"detail": "Не удалось подтвердить создание черновика. Проверьте адрес и состояние сохранения.",
                                  "code": "draft_creation_conflict"})

    def test_complete_first_save_and_immutable_replay(self):
        fields = {"name": "Исходный автор", "biography": "Проверенная биография"}
        _, author = self.call("POST", "/registry/authors", 201, fields)
        self.authors.append(UUID(author["id"]))
        meta = {"author_ids": [author["id"]], "source_ids": [], "abstract": "Аннотация", "keywords": ["История"]}
        payload = self.payload(category_id=str(self.category), content="<p>" + "Текст " * 1500 + "</p>", metadata=meta)
        _, created = self.call("POST", "/drafts", 201, payload)
        self.assertEqual(created, {"publication_id": payload["uid"], "version": 1, "title": "Первый материал",
                                  "content": payload["content"], "published_version": None, "state_version": 0,
                                  "status": "draft", "category_id": str(self.category),
                                  "metadata": {"authors": [{key: value for key, value in author.items() if key != "version"}], "abstract": "Аннотация", "keywords": ["История"],
                                               "bibliography": []}, "cover_asset_id": None})
        draft = f"/drafts/{payload['uid']}"
        _, saved = self.call("GET", draft, 200)
        self.assertEqual({**saved, "cover_asset_id": saved.get("cover_asset_id")}, created)
        _, history = self.call("GET", draft + "/revisions", 200)
        self.assertEqual([row["version"] for row in history["items"]], [1])
        _, revision = self.call("GET", draft + "/revisions/1", 200)
        self.assertEqual((revision["content"], revision["metadata"]), (payload["content"], created["metadata"]))
        row, = self.rows()
        self.assertEqual((row.id, row.owner_uid, row.draft_version, row.revisions),
                         (UUID(payload["uid"]), self.users["owner"], 1, 1))
        self.assertRegex(row.creation_request_hash, r"^[0-9a-f]{64}$")
        # Registry changes cannot alter the snapshot or break a lost-201 retry.
        self.call("PUT", f"/registry/authors/{author['id']}", 200,
                  {**fields, "name": "Новый автор", "expected_version": 1})
        _, repeated = self.call("POST", "/drafts", 200, dict(reversed(list(payload.items()))))
        self.assertEqual(repeated, created)
        self.assertEqual(self.rows(), [row])
        self.conflict(payload, actor="other")
        self.conflict({**payload, "content": "Иной текст"})
        self.conflict({**payload, "uid": str(uuid4())})
        self.conflict({**payload, "slug": "another-address"})
        self.assertEqual(self.rows(), [row])
        _, changed = self.call("PUT", draft, 200,
                               {"expected_version": 1, "title": "Обновлено", "content": "<p>Новая редакция</p>"})
        self.assertEqual(changed["version"], 2)
        self.conflict(payload)
        self.assertEqual(self.call("GET", draft, 200)[1], changed)
        row, = self.rows()
        self.assertEqual((row.draft_version, row.revisions), (2, 2))
        state_payload = self.payload()
        self.call("POST", "/drafts", 201, state_payload)
        state_path = f"/drafts/{state_payload['uid']}"
        _, archived = self.call("POST", state_path + "/lifecycle", 200,
                                {"operation": "archive", "expected_version": 1, "expected_state_version": 0})
        self.assertEqual((archived["version"], archived["state_version"], archived["status"]), (1, 1, "archived"))
        self.conflict(state_payload)
        self.assertEqual(self.call("GET", state_path, 200)[1]["status"], "archived")

    def test_invalid_or_denied_creation_leaves_no_rows_and_legacy_unchanged(self):
        payload = self.payload()
        for invalid in [dict(payload, uid="invalid"), {k: v for k, v in payload.items() if k != "content"},
                        {k: v for k, v in payload.items() if k != "uid"}, dict(payload, category_id=str(uuid4())),
                        dict(payload, content="x" * (512 * 1024 + 1)), dict(payload, content="\0"),
                        dict(payload, metadata=None), dict(payload, metadata={"not_valid": True}),
                        dict(payload, metadata={"author_ids": [str(uuid4())], "source_ids": [], "abstract": "", "keywords": []}),
                        dict(payload, owner_uid=str(self.users["other"]))]:
            with self.subTest(fields=sorted(invalid.keys())):
                self.call("POST", "/drafts", 422, invalid)
                self.assertEqual(self.rows(), [])
        self.call("POST", "/drafts", 401, payload, actor=None)
        self.call("POST", "/drafts", 403, payload, origin="https://invalid.test")
        self.call("POST", "/drafts", 403, payload, actor="corrector")
        self.call("POST", "/drafts", 403, {**payload, "content": f'<img data-logos-editor-image="{uuid4()}" alt="Закрытое изображение">'}, actor="author")
        self.call("POST", "/drafts", 403, {**payload, "metadata": {"author_ids": [], "source_ids": [], "abstract": "", "keywords": [],
                    "reading_context": {"attachments": [{"asset_id": str(uuid4()), "description": "Закрытый файл"}]}}}, actor="author")
        self.assertEqual(self.rows(), [])
        self.call("POST", "/drafts", 413, {"slug": "oversized-legacy", "title": "x" * 5000})
        old_payload = {"slug": payload["slug"], "title": "Старый режим"}
        _, legacy = self.call("POST", "/drafts", 201, old_payload)
        self.assertEqual(legacy, {"publication_id": legacy["publication_id"], "version": 0})
        old_row, = self.rows()
        self.assertEqual((old_row.creation_request_hash, old_row.draft_version, old_row.revisions), (None, 0, 0))
        self.conflict({**old_payload, "uid": legacy["publication_id"], "content": ""})
        self.assertEqual(self.rows(), [old_row])
        # Explicit first Save of an empty new draft still creates a single revision.
        empty = self.payload(content="")
        _, saved = self.call("POST", "/drafts", 201, empty, actor="author")
        self.assertEqual((saved["version"], saved["content"]), (1, ""))
        self.assertEqual(self.call("POST", "/drafts", 200, empty, actor="author")[1], saved)

    def test_concurrent_duplicate_and_foreign_uid_are_atomic(self):
        payload = self.payload()
        barrier = Barrier(2)
        def request(actor, value):
            barrier.wait(timeout=5)
            return self.call("POST", "/drafts", (200, 201, 409), value, actor=actor)
        with ThreadPoolExecutor(max_workers=2) as executor:
            replies = [executor.submit(request, "owner", payload) for _ in range(2)]
            results = [r.result(timeout=12) for r in replies]
        self.assertEqual(sorted(status for status, _ in results), [200, 201])
        self.assertEqual(results[0][1], results[1][1])
        row, = self.rows()
        self.assertEqual((row.id, row.owner_uid, row.draft_version, row.revisions),
                         (UUID(payload["uid"]), self.users["owner"], 1, 1))
        # Separate grants race on the same unique slug/UUID; neither may access
        # the other's result as an idempotent retry.
        payload2 = self.payload()
        barrier = Barrier(2)
        with ThreadPoolExecutor(max_workers=2) as executor:
            replies = [executor.submit(request, actor, payload2) for actor in ("owner", "other")]
            results = [r.result(timeout=12) for r in replies]
        self.assertEqual(sorted(status for status, _ in results), [201, 409])
        failure, = [body for status, body in results if status == 409]
        self.assertEqual(failure["code"], "draft_creation_conflict")
        self.assertEqual(set(failure), {"detail", "code"})
        rows = self.rows()
        self.assertEqual(len(rows), 2)
        self.assertTrue(all((r.draft_version, r.revisions) == (1, 1) for r in rows))

    def status(self, payload, expected, *, path_uid=None, actor="owner", origin=None):
        _, value = self.call("POST", f"/drafts/{path_uid or payload['uid']}/initial-status", expected,
                             payload, actor=actor, origin=origin)
        return value

    def status_snapshot(self):
        """Capture all fixture rows, not just owned drafts; status cannot write audit or sessions."""
        with self.engine.connect() as conn:
            return tuple(conn.execute(text(sql)).one() for sql in (
                "SELECT count(*),coalesce(md5(string_agg(to_jsonb(p)::text,'' ORDER BY p.id)),'') FROM publications p",
                "SELECT count(*),coalesce(md5(string_agg(to_jsonb(r)::text,'' ORDER BY publication_id,version)),'') FROM publication_draft_revisions r",
                "SELECT count(*),coalesce(md5(string_agg(to_jsonb(a)::text,'' ORDER BY a.id)),'') FROM editor_admin_audit a",
                "SELECT count(*),coalesce(md5(string_agg(to_jsonb(s)::text,'' ORDER BY s.session_uid)),'') FROM editor_sessions s",
            ))

    def test_initial_status_reads_exact_committed_snapshot_and_rejects_mismatch(self):
        fields = {"name": "Автор проверки", "biography": "Исходная биография"}
        _, author = self.call("POST", "/registry/authors", 201, fields)
        self.authors.append(UUID(author["id"]))
        payload = self.payload(content="<p>" + "Текст " * 1500 + "</p>", category_id=str(self.category),
                               metadata={"author_ids": [author["id"]], "source_ids": [], "abstract": "Аннотация", "keywords": []})
        _, created = self.call("POST", "/drafts", 201, payload)  # Simulated lost 201, actual commit.
        self.call("PUT", f"/registry/authors/{author['id']}", 200,
                  {**fields, "name": "Изменённый справочник", "expected_version": 1})
        before = self.status_snapshot()
        self.assertEqual(self.status(payload, 200), created)
        self.assertEqual(self.status(dict(reversed(list(payload.items()))), 200), created)
        self.assertEqual(self.call("GET", f"/drafts/{payload['uid']}", 200, actor="other")[1]["publication_id"], payload["uid"])
        generic = {"detail": "Не удалось подтвердить создание черновика. Проверьте адрес и состояние сохранения.",
                   "code": "draft_creation_conflict"}
        for changed, actor in [(payload, "other"), ({**payload, "content": "Новый текст"}, "owner"),
                               ({**payload, "slug": "other-slug"}, "owner"),
                               ({**payload, "metadata": {**payload["metadata"], "abstract": "Иная аннотация"}}, "owner")]:
            self.assertEqual(self.status(changed, 409, actor=actor), generic)
        self.assertEqual(self.status({**payload, "uid": str(uuid4())}, 404), {"detail": "Черновик не найден", "code": "draft_creation_absent"})
        self.assertEqual(self.status_snapshot(), before)
        # An authorized edit or lifecycle transition never confirms the old first-save packet.
        path = f"/drafts/{payload['uid']}"
        self.call("PUT", path, 200, {"expected_version": 1, "title": "Новая версия", "content": "Новый текст"})
        before = self.status_snapshot()
        self.assertEqual(self.status(payload, 409), generic)
        self.assertEqual(self.status_snapshot(), before)
        second = self.payload()
        self.call("POST", "/drafts", 201, second)
        self.call("POST", f"/drafts/{second['uid']}/lifecycle", 200,
                  {"operation": "archive", "expected_version": 1, "expected_state_version": 0})
        before = self.status_snapshot()
        self.assertEqual(self.status(second, 409), generic)
        self.assertEqual(self.status_snapshot(), before)
        legacy = self.call("POST", "/drafts", 201, {"slug": "legacy-status-" + str(uuid4()), "title": "Старая форма"})[1]
        legacy_packet = self.payload(uid=legacy["publication_id"], title="Старая форма", content="")
        before = self.status_snapshot()
        self.assertEqual(self.status(legacy_packet, 409), generic)
        self.assertEqual(self.status_snapshot(), before)

    def test_initial_status_absence_even_for_rejected_frozen_payload_and_permissions(self):
        absent = self.payload()
        before = self.status_snapshot()
        self.assertEqual(self.status(absent, 404), {"detail": "Черновик не найден", "code": "draft_creation_absent"})
        # The original frozen request may now be rejected by the creation API;
        # verification must still establish absence without re-validating registries.
        for invalid in [{**absent, "category_id": str(uuid4())}, {**absent, "slug": "Неподходящий адрес"},
                        {**absent, "title": ""}, {**absent, "content": "x" * (512 * 1024 + 1)},
                        {**absent, "metadata": {"unrecognized": True}}, {**absent, "metadata": None}]:
            self.call("POST", "/drafts", 422, invalid)
            self.assertEqual(self.status(invalid, 404), {"detail": "Черновик не найден", "code": "draft_creation_absent"})
        self.status(absent, 401, actor=None)
        self.status(absent, 403, actor="corrector")
        self.status(absent, 403, origin="https://invalid.test")
        self.status(absent, 422, path_uid=str(uuid4()))
        self.status({k: v for k, v in absent.items() if k != "content"}, 422)
        self.status({**absent, "owner_uid": str(self.users["other"])}, 422)
        self.status({**absent, "content": "x" * (2 * 1024 * 1024)}, 413)
        self.assertEqual(self.status_snapshot(), before)
        # A current role loss cannot confirm even the owner's unchanged packet.
        own = self.payload()
        self.call("POST", "/drafts", 201, own, actor="author")
        self.assertEqual(self.status(own, 200, actor="author")["publication_id"], own["uid"])
        with self.engine.begin() as conn:
            conn.execute(text("UPDATE editor_grants SET editor_role='corrector' WHERE user_uid=:uid"),
                         {"uid": self.users["author"]})
        before = self.status_snapshot()
        self.status(own, 403, actor="author")
        self.assertEqual(self.status_snapshot(), before)

    def test_initial_status_concurrent_first_post_and_absence_conflict_are_safe(self):
        payload = self.payload()
        barrier = Barrier(2)
        def create():
            barrier.wait(timeout=5)
            return self.call("POST", "/drafts", 201, payload)[1]
        def check():
            barrier.wait(timeout=5)
            return self.call("POST", f"/drafts/{payload['uid']}/initial-status", (200, 404), payload)
        with ThreadPoolExecutor(max_workers=2) as executor:
            creation = executor.submit(create)
            verification = executor.submit(check)
            created = creation.result(timeout=12)
            status, body = verification.result(timeout=12)
        if status == 200:
            self.assertEqual(body, created)
        else:
            self.assertEqual(body, {"detail": "Черновик не найден", "code": "draft_creation_absent"})
        before = self.status_snapshot()
        self.assertEqual(self.status(payload, 200), created)
        self.conflict({**payload, "title": "Изменённое после отсутствия"})
        self.assertEqual(self.status({**payload, "title": "Изменённое после отсутствия"}, 409)["code"], "draft_creation_conflict")
        self.assertEqual(self.status_snapshot(), before)
        row, = self.rows()
        self.assertEqual((row.id, row.draft_version, row.revisions), (UUID(payload["uid"]), 1, 1))


    def test_initial_status_rechecks_current_media_role_and_revoked_session(self):
        from io import BytesIO
        from PIL import Image
        from components.editorial_media import prepare_editor_image, store_editor_image
        png = BytesIO()
        Image.new("RGB", (2, 2), "red").save(png, format="PNG")
        with Session(self.engine) as db, db.begin():
            asset = store_editor_image(db, prepare_editor_image(png.getvalue(), "image/png", "fixture.png"))
        self.assets.append(UUID(asset["id"]))
        payload = self.payload(content=f'<img data-logos-editor-image="{asset["id"]}" alt="Синтетическое изображение">')
        _, created = self.call("POST", "/drafts", 201, payload)
        before = self.status_snapshot()
        self.assertEqual(self.status(payload, 200), created)
        self.assertEqual(self.status_snapshot(), before)
        # A current author still owns the draft and can create text; it cannot
        # re-authorize a first-save packet containing private illustrations.
        with self.engine.begin() as conn:
            conn.execute(text("UPDATE editor_grants SET editor_role='author' WHERE user_uid=:uid"),
                         {"uid": self.users["owner"]})
        before = self.status_snapshot()
        self.status(payload, 403)
        self.assertEqual(self.status_snapshot(), before)
        with self.engine.begin() as conn:
            conn.execute(text("UPDATE editor_sessions SET revoked_at=now() WHERE user_uid=:uid"),
                         {"uid": self.users["owner"]})
        before = self.status_snapshot()
        self.status(payload, 401)
        self.status(self.payload(), 401)
        self.assertEqual(self.status_snapshot(), before)
