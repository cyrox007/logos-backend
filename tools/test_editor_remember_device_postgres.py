"""Actual HTTPS + PostgreSQL remembered-device contract, isolated synthetic users."""
import hashlib
import json
import os
import ssl
from datetime import timedelta
from http.cookies import SimpleCookie
from unittest import TestCase
from urllib.error import HTTPError
from urllib.request import build_opener, HTTPSHandler, ProxyHandler, Request
from urllib.parse import urlsplit
from uuid import uuid4

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from components.auth.editor_sessions import (
    approve_qr_login, finish_qr_login, issue_after_verified_login,
    set_editor_password, start_qr_login,
)


class RememberDeviceContract(TestCase):
    def test_password_opt_in_absolute_idle_and_existing_revocation(self):
        target = make_url(os.environ["LOGOS_EDITOR_TEST_DSN"])
        origin = os.environ["LOGOS_EDITOR_TEST_HTTPS"]
        self.assertEqual(target.host, "127.0.0.1")
        self.assertTrue(target.database.endswith("_test"))
        self.assertEqual(urlsplit(origin).hostname, "127.0.0.1")
        self.assertEqual(urlsplit(origin).scheme, "https")
        engine = create_engine(target)
        self.addCleanup(engine.dispose)
        prefix = uuid4().hex[:12]
        a, b, admin = uuid4(), uuid4(), uuid4()
        ids = [a, b, admin]
        password = "stand-only-test-passphrase"
        with Session(engine) as db, db.begin():
            for uid, role, suffix in [(a, "author", "a"), (b, "editor", "b"), (admin, "admin", "admin")]:
                db.execute(text("""INSERT INTO users(uid,phone,email,password,firstname,surname,
                    patronymic,monc,holy_orders,role,user_image,status,register_date,is_deleted)
                    VALUES(:id,:phone,:email,'fixture-only','Test','','',false,false,999,'fixture','offline',now(),false)"""),
                    {"id": uid, "phone": str(uid), "email": f"{uid}@example.test"})
                db.execute(text("INSERT INTO editor_grants(user_uid,editor_role) VALUES(:uid,:role)"),
                           {"uid": uid, "role": role})
                set_editor_password(db, uid, prefix+"-"+suffix, password)
            admin_token = issue_after_verified_login(db, admin)

        def cleanup():
            with engine.begin() as conn:
                conn.execute(text("DELETE FROM editor_admin_audit WHERE actor_uid=ANY(:ids) OR target_uid=ANY(:ids)"), {"ids": ids})
                conn.execute(text("DELETE FROM users WHERE uid=ANY(:ids)"), {"ids": ids})
        self.addCleanup(cleanup)
        opener = build_opener(ProxyHandler({}), HTTPSHandler(
            context=ssl.create_default_context(cafile=os.environ["LOGOS_EDITOR_TEST_CERT"])))

        def call(method, path, status, token=None, body=None, source=origin):
            headers = {"Origin": source}
            if token:
                headers["Cookie"] = "__Secure-logos-editor=" + token
            data = None
            if body is not None:
                data = json.dumps(body).encode()
                headers["Content-Type"] = "application/json"
            req = Request(origin + "/api/editor" + path, method=method, headers=headers, data=data)
            try:
                response = opener.open(req, timeout=5)
            except HTTPError as exc:
                response = exc
            with response:
                raw = response.read()
                self.assertEqual(response.status, status, (method, path, raw))
                self.assertEqual(response.headers.get("Cache-Control"), "no-store")
                self.assertNotIn(password.encode(), raw)
                self.assertNotIn(b"token_digest", raw)
                return response.headers, json.loads(raw) if raw else None

        def login(user, remember=None, previous=None):
            body = {"login": prefix+"-"+user, "password": password}
            if remember is not None:
                body["remember"] = remember
            headers, response = call("POST", "/session/password", 204, previous, body)
            self.assertIsNone(response)
            cookie = SimpleCookie(headers["Set-Cookie"])["__Secure-logos-editor"]
            self.assertTrue(cookie["secure"] and cookie["httponly"])
            self.assertEqual(cookie["samesite"].lower(), "strict")
            self.assertEqual(cookie["path"], "/api/editor")
            self.assertEqual(cookie["max-age"], str(2592000 if remember else 28800))
            self.assertFalse(cookie["domain"])
            return cookie.value

        def digest(token):
            return hashlib.sha256(token.encode("ascii")).hexdigest()

        def row(token):
            with engine.connect() as conn:
                return conn.execute(text("""SELECT session_uid,created_at,expires_at,idle_expires_at,revoked_at
                    FROM editor_sessions WHERE token_digest=:digest"""), {"digest": digest(token)}).one()

        def shift(token, assignments):
            # Synthetic stand only; model time passing without sleeping or changing clock.
            with engine.begin() as conn:
                conn.execute(text(f"UPDATE editor_sessions SET {assignments} WHERE token_digest=:digest"),
                             {"digest": digest(token)})

        def remembered():
            with Session(engine) as db, db.begin():
                return issue_after_verified_login(db, a, remember=True)

        normal = login("a")
        explicit_false = login("a", False)
        persistent = login("a", True)
        for token in (normal, explicit_false):
            short = row(token)
            self.assertIsNone(short.idle_expires_at)
            self.assertEqual(short.expires_at-short.created_at, timedelta(hours=8))
        first = row(persistent)
        self.assertEqual(first.expires_at-first.created_at, timedelta(days=30))
        self.assertEqual(first.idle_expires_at-first.created_at, timedelta(days=7))
        self.assertEqual(call("GET", "/me", 200, persistent)[1]["uid"], str(a))
        self.assertEqual(row(persistent), first)  # No write for ordinary requests.
        shift(persistent, "idle_expires_at=now()+interval '5 days'")
        waiting = row(persistent)
        call("GET", "/me", 403, persistent, source="https://elsewhere.test")
        call("GET", "/users", 403, persistent)  # Permission denial rolls back renewal.
        self.assertEqual(row(persistent), waiting)
        call("GET", "/me", 200, persistent)
        renewed = row(persistent)
        self.assertGreater(renewed.idle_expires_at, waiting.idle_expires_at)
        self.assertEqual(renewed.expires_at, first.expires_at)
        call("GET", "/me", 200, persistent)
        self.assertEqual(row(persistent), renewed)
        effective = call("GET", f"/users/{a}/sessions", 200, admin_token)[1]
        item = next(x for x in effective["items"] if x["id"] == str(renewed.session_uid))
        self.assertEqual(item["expires_at"], renewed.idle_expires_at.isoformat())

        capped = remembered()
        shift(capped, "expires_at=now()+interval '2 days',idle_expires_at=now()+interval '1 day'")
        call("GET", "/me", 200, capped)
        self.assertEqual(row(capped).idle_expires_at, row(capped).expires_at)
        idle_expired = remembered()
        shift(idle_expired, "created_at=now()-interval '8 days',expires_at=now()+interval '22 days',idle_expires_at=now()-interval '1 hour'")
        call("GET", "/me", 401, idle_expired)
        absolute_expired = remembered()
        shift(absolute_expired, "created_at=now()-interval '31 days',expires_at=now()-interval '1 day',idle_expires_at=now()-interval '1 day'")
        call("GET", "/me", 401, absolute_expired)
        shift(normal, "created_at=now()-interval '9 hours',expires_at=now()-interval '1 hour'")
        call("GET", "/me", 401, normal)
        self.assertIsNone(row(normal).idle_expires_at)
        active = call("GET", f"/users/{a}/sessions", 200, admin_token)[1]
        self.assertNotIn(str(row(idle_expired).session_uid), [x["id"] for x in active["items"]])

        # Old/invalid clients cannot silently opt in; failed auth does not revoke.
        call("POST", "/session/password", 400, persistent,
             {"login": prefix+"-a", "password": password, "remember": "true"})
        call("POST", "/session/password", 401, persistent,
             {"login": prefix+"-b", "password": "wrong-passphrase"})
        call("GET", "/me", 200, persistent)
        replacement = login("b", previous=persistent)
        call("GET", "/me", 401, persistent)
        self.assertIsNotNone(row(persistent).revoked_at)
        self.assertEqual(call("GET", "/me", 200, replacement)[1]["uid"], str(b))
        call("GET", "/me", 200, explicit_false)  # Another browser remains signed in.
        long_b = login("b", True)
        headers, _ = call("DELETE", "/session", 204, long_b)
        self.assertIn("Max-Age=0", headers["Set-Cookie"])
        call("GET", "/me", 401, long_b)

        # QR approval never outlives the source idle deadline; a valid approval
        # on a remembered device issues only the legacy short desktop session.
        with Session(engine) as db, db.begin():
            source = issue_after_verified_login(db, a, remember=True)
            qr, secret = start_qr_login(db)
            self.assertTrue(approve_qr_login(db, qr, source))
            status, desktop = finish_qr_login(db, qr, secret)
            self.assertEqual(status, "signed_in")
            qr2, secret2 = start_qr_login(db)
            self.assertTrue(approve_qr_login(db, qr2, source))
        self.assertIsNone(row(desktop).idle_expires_at)
        shift(source, "created_at=now()-interval '8 days',expires_at=now()+interval '22 days',idle_expires_at=now()-interval '1 hour'")
        with Session(engine) as db, db.begin():
            self.assertEqual(finish_qr_login(db, qr2, secret2), ("gone", None))
        role_token = remembered()
        call("POST", f"/users/{a}", 200, admin_token, {"action": "role", "role": "corrector"})
        call("GET", "/me", 401, role_token)
        password_token = remembered()
        with Session(engine) as db, db.begin():
            set_editor_password(db, a, prefix+"-a", "replacement-stand-password")
        call("GET", "/me", 401, password_token)
        blocked_token = remembered()
        call("POST", f"/users/{a}", 200, admin_token, {"action": "block", "blocked": True})
        call("GET", "/me", 401, blocked_token)
        call("POST", f"/users/{a}", 200, admin_token, {"action": "block", "blocked": False})
        call("GET", "/me", 401, blocked_token)
        # Existing unchanged login quota still applies: eight attempts per peer.
        call("POST", "/session/password", 401, body={"login": prefix+"-a", "password": password})
        limited, _ = call("POST", "/session/password", 429, body={"login": prefix+"-b", "password": password})
        self.assertGreater(int(limited["Retry-After"]), 0)
