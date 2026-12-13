"""Exercise the stand fixture over real HTTP without accessing JSINT or a DB."""
from http.client import HTTPConnection
import json
from threading import Thread
import unittest
from wsgiref.simple_server import WSGIRequestHandler, make_server

from logos_contract_fixture import API, CONTRACT, MEDIA, ORIGIN, STAND_BASE, application


class QuietHandler(WSGIRequestHandler):
    def log_message(self, fmt, *args):
        pass


class PublicFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = make_server("127.0.0.1", 0, application, handler_class=QuietHandler)
        cls.thread = Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.thread.join()
        cls.server.server_close()

    def request(self, path, *, method="GET", headers=None):
        client = HTTPConnection("127.0.0.1", self.server.server_port, timeout=4)
        try:
            client.request(method, path, headers=headers or {})
            response = client.getresponse()
            return response.status, {key.lower(): value for key, value in response.getheaders()}, response.read()
        finally:
            client.close()

    def test_all_current_frontend_routes_expose_version_and_shape(self):
        for suffix, key in [
            ("/bootstrap", "latest_publications"), ("/categories", "items"),
            ("/publications", "items"), ("/publications/sample-article", "item"), ("/pages/about", "page"),
        ]:
            with self.subTest(suffix=suffix):
                status, headers, body = self.request(API + suffix, headers={"Origin": ORIGIN})
                self.assertEqual(status, 200)
                self.assertEqual(headers["x-jsint-public-api"], CONTRACT)
                self.assertEqual(headers["access-control-allow-origin"], ORIGIN)
                self.assertIn("X-JSInt-Public-API", headers["access-control-expose-headers"])
                self.assertIn(key, json.loads(body))
        value = json.loads(self.request(API + "/bootstrap")[2])
        self.assertEqual(value["contract"], CONTRACT)
        self.assertEqual([x["data"]["schema"] for x in value["latest_publications"]],
                         ["logos.article", "logos.lecture"])
        self.assertTrue(all(x["data"]["version"] == 1 for x in value["latest_publications"]))
        self.assertTrue(all("content" not in x for x in value["latest_publications"]))

    def test_pagination_filters_content_and_media(self):
        value = json.loads(self.request(API + "/publications?category=samples&type=lecture&limit=1")[2])
        self.assertEqual(value["pagination"], {"limit": 1, "offset": 0, "total": 1})
        self.assertEqual(value["items"][0]["slug"], "sample-lecture")
        item = json.loads(self.request(API + "/publications/sample-article")[2])["item"]
        self.assertIn(f'src="{STAND_BASE}{MEDIA}"', item["content"])
        self.assertEqual(self.request(MEDIA)[1]["content-type"], "image/svg+xml")

    def test_unknown_content_invalid_query_and_no_write(self):
        for path in [API + "/publications/sample-draft", API + "/pages/missing", API.replace("logos", "other") + "/bootstrap"]:
            self.assertEqual(self.request(path)[0], 404)
        self.assertEqual(self.request(API + "/publications?limit=invalid")[0], 400)
        self.assertEqual(self.request(API + "/publications", method="POST")[0], 405)

    def test_api_errors_remain_readable_only_to_the_allowed_frontend(self):
        for suffix, method, code in [
            ("/publications/absent", "GET", 404),
            ("/pages/absent", "HEAD", 404),
            ("/publications?limit=invalid", "GET", 400),
            ("/publications", "POST", 405),
        ]:
            with self.subTest(suffix=suffix, method=method):
                path = API + suffix
                status, headers, body = self.request(path, method=method, headers={"Origin": ORIGIN})
                self.assertEqual((status, body), (code, b""))
                self.assertEqual(headers["access-control-allow-origin"], ORIGIN)
                self.assertEqual(headers["x-jsint-public-api"], CONTRACT)
                self.assertEqual(headers["vary"], "Origin")
                self.assertNotIn("etag", headers)
                if code == 405:
                    self.assertEqual(headers["allow"], "GET, HEAD")
                for origin in (None, "https://other.example.test"):
                    status, headers, body = self.request(path, method=method, headers={"Origin": origin} if origin else {})
                    self.assertEqual((status, body), (code, b""))
                    self.assertNotIn("access-control-allow-origin", headers)
        for path in (API.replace("logos", "other") + "/bootstrap", MEDIA + "/missing"):
            status, headers, body = self.request(path, headers={"Origin": ORIGIN})
            self.assertEqual((status, body), (404, b""))
            self.assertNotIn("access-control-allow-origin", headers)

    def test_denies_cors_for_other_origin_and_preserves_etag(self):
        path = API + "/categories"
        status, headers, _ = self.request(path, headers={"Origin": "https://other.example.test"})
        self.assertEqual(status, 200)
        self.assertNotIn("access-control-allow-origin", headers)
        status, headers, body = self.request(path, headers={"Origin": ORIGIN, "If-None-Match": headers["etag"]})
        self.assertEqual((status, body), (304, b""))
        self.assertEqual(headers["access-control-allow-origin"], ORIGIN)


if __name__ == "__main__":
    unittest.main()
