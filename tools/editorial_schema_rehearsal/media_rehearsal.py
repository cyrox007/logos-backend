"""Rehearse file transfer and URL remapping with synthetic inputs only."""

from functools import partial
from hashlib import sha256
from html import escape
from http.client import HTTPConnection
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Thread
from urllib.parse import urlsplit
from wsgiref.simple_server import make_server

import sqlalchemy as sa

from http_rehearsal import QuietHandler, fixture, payload
from import_rehearsal import media

# Explicit legacy variants: no basename guessing or arbitrary HTML rewriting.
LEGACY = {
    "/old/assets/shared.bin": "shared-image",
    "/old/assets/shared-small.bin": "shared-image",
    "/old/assets/private.bin": "private-file",
}
MEDIA_PATH = "/fixture-media/"


def digest(data):
    return sha256(data).hexdigest()


def matches(data, row):
    return len(data) == row.size_bytes and digest(data) == row.sha256


def transfer(source, target, row):
    data = source.read_bytes()
    if not matches(data, row):
        raise ValueError("source length or checksum mismatch")
    with NamedTemporaryFile(dir=target.parent, prefix=".copy-") as pending:
        pending.write(data)
        pending.flush()
        if not matches(Path(pending.name).read_bytes(), row):
            raise ValueError("copy length or checksum mismatch")
        try:
            target.hardlink_to(pending.name)
        except FileExistsError:
            if not matches(target.read_bytes(), row):
                raise ValueError("destination collision") from None
            return "already-copied"
    return "copied"


def remap(raw, rows):
    parts = urlsplit(raw)
    if parts.scheme or parts.netloc or parts.query or parts.fragment:
        return None
    key = LEGACY.get(parts.path)
    return MEDIA_PATH + key if key in rows and rows[key].is_public else None


def render(rows):
    main = remap("/old/assets/shared.bin", rows)
    small = remap("/old/assets/shared-small.bin", rows)
    assert main and small
    main, small = escape(main, quote=True), escape(small, quote=True)
    return f'<p>Вымышленный текст</p><img src="{main}" srcset="{main} 1x, {small} 2x"><a href="{main}">Файл</a>'


def exercise_media(engine, work):
    source, destination = work / "synthetic-source", work / "synthetic-destination"
    source.mkdir(mode=0o700)
    destination.mkdir(mode=0o700)
    for key, _, _, data in media:
        (source / key).write_bytes(data)
    original = {p.name: digest(p.read_bytes()) for p in source.iterdir()}
    with engine.connect().execution_options(postgresql_readonly=True) as db:
        rows = {r.storage_key.removeprefix("fixture/"): r for r in db.execute(sa.text(
            "SELECT storage_key, sha256, size_bytes, is_public FROM media_assets ORDER BY storage_key"
        ))}
    assert set(rows) == {"shared-image", "private-file"}
    assert rows["shared-image"].is_public and not rows["private-file"].is_public
    assert [transfer(source / k, destination / k, r) for k, r in rows.items()] == ["copied"] * 2
    assert [transfer(source / k, destination / k, r) for k, r in rows.items()] == ["already-copied"] * 2
    assert {p.name for p in destination.iterdir()} == set(rows)
    assert all(matches((destination / k).read_bytes(), r) for k, r in rows.items())

    row = rows["shared-image"]
    bad = work / "bad-source"
    collision = work / "bad-destination"
    probe = b"x" * row.size_bytes
    bad.write_bytes(probe)
    def reject(src, reason):
        try:
            transfer(src, collision, row)
        except ValueError as exc:
            assert str(exc) == reason
        else:
            raise AssertionError(reason)

    reject(bad, "source length or checksum mismatch")
    assert not collision.exists()
    collision.write_bytes(probe)
    reject(source / "shared-image", "destination collision")
    assert collision.read_bytes() == probe
    assert not list(work.glob(".copy-*"))
    assert {p.name: digest(p.read_bytes()) for p in source.iterdir()} == original

    for legacy in ("/old/assets/private.bin", "/old/assets/jsint.bin",
                   "/elsewhere/shared.bin", "/old/assets/missing.bin",
                   "/old/assets/shared.bin?q=1", "/old/assets/shared.bin#x",
                   "https://fixture.invalid/old/assets/shared.bin"):
        assert remap(legacy, rows) is None

    def lookup(path, env):
        result = payload(engine, path, env)
        if result and path == fixture.API + "/publications/logos-alias":
            result["item"]["content"] = render(rows)
        return result

    api = partial(fixture.application, payload_lookup=lookup, serve_media=False)

    def app(env, start_response):
        path = env["PATH_INFO"]
        if not path.startswith(MEDIA_PATH):
            return api(env, start_response)
        key = path.removeprefix(MEDIA_PATH)
        method = env["REQUEST_METHOD"]
        if key not in rows or not rows[key].is_public or method not in {"GET", "HEAD"}:
            start_response("404 Not Found", [("Content-Length", "0")])
            return [b""]
        data = (destination / key).read_bytes()
        start_response("200 OK", [("Content-Type", "application/octet-stream"),
                                 ("Content-Length", str(len(data))), ("X-Content-Type-Options", "nosniff")])
        return [data if method == "GET" else b""]

    with make_server("127.0.0.1", 0, app, handler_class=QuietHandler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        thread.start()
        try:
            def get(path, status, method="GET"):
                connection = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
                try:
                    connection.request(method, path)
                    response = connection.getresponse()
                    assert response.status == status, (path, response.status)
                    return response.read()
                finally:
                    connection.close()

            html = json.loads(get(fixture.API + "/publications/logos-alias", 200))["item"]["content"]
            assert html == render(rows) and html.count(MEDIA_PATH + "shared-image") == 4
            assert "/old/assets/" not in html and "private-file" not in html
            assert matches(get(MEDIA_PATH + "shared-image", 200), row)
            assert get(MEDIA_PATH + "shared-image", 200, "HEAD") == b""
            for key in ("private-file", "jsint-file", "unknown"):
                assert get(MEDIA_PATH + key, 404) == b""
        finally:
            server.shutdown()
            thread.join()
    print("PASS media: exact bytes, replay, mismatch and collision; explicit src/href/srcset; private, JSINT and unknown are not served")
