"""oc#198: the web version an open page compares against. web/ moves it, web/tests/ doesn't, and every served page carries
the version it was served at as a real <meta name="room-web"> element.

    python -m unittest room.tests.test_webver
"""
import json
import pathlib
import re
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

from room import config, server
from room.store import Store

COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
WEB_META_RE = re.compile(r"""<meta\s+name="room-web"\s+content="([0-9a-f]+)">""")


class WebVersion(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.web = pathlib.Path(tmp.name)
        (self.web / "tests").mkdir()
        (self.web / "index.html").write_text("<!doctype html><head><!-- <meta name=\"room-token\"> goes here --></head>",
                                             encoding="utf-8")
        (self.web / "x.js").write_text("one", encoding="utf-8")
        (self.web / "tests" / "y.mjs").write_text("one", encoding="utf-8")
        patch = mock.patch.object(config, "WEB_DIR", self.web)
        patch.start()
        self.addCleanup(patch.stop)

    def get(self, path):
        srv = server.make_server(Store(), "tok", port=0)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        with urllib.request.urlopen(f"http://127.0.0.1:{srv.server_address[1]}{path}") as r:
            return r.read().decode("utf-8")

    def test_a_web_file_moves_the_version_and_a_test_file_does_not(self):
        before = server.web_version()
        (self.web / "tests" / "y.mjs").write_text("two, longer", encoding="utf-8")
        self.assertEqual(server.web_version(), before)
        (self.web / "x.js").write_text("two, longer", encoding="utf-8")
        self.assertNotEqual(server.web_version(), before)

    def test_a_file_that_vanishes_mid_walk_is_skipped_and_another_stat_failure_is_a_named_503(self):
        """cc1#7: an OSError from the stat 500'd `/`, so a landing mid-walk left the page unable to load."""
        real = server.os.stat

        def vanish(path, *a, **kw):
            if str(path).endswith("x.js"):
                raise FileNotFoundError(path)
            return real(path, *a, **kw)
        with mock.patch.object(server.os, "stat", vanish):
            self.assertRegex(server.web_version(), r"^[0-9a-f]{16}$")
            self.assertIn('content="', self.get("/"))

        def denied(path, *a, **kw):
            if str(path).endswith("x.js"):
                raise PermissionError(path)
            return real(path, *a, **kw)
        with mock.patch.object(server.os, "stat", denied):
            for path in ("/", "/api/web-version"):
                with self.assertRaises(urllib.error.HTTPError) as cm:
                    self.get(path)
                self.assertEqual(cm.exception.code, 503)
                self.assertIn("web version is unreadable", json.loads(cm.exception.read())["detail"])

    def test_a_served_page_carries_its_version_as_an_element_and_the_route_answers_the_same(self):
        for path in ("/", "/web/index.html"):
            html = COMMENT_RE.sub("", self.get(path))   # an element, never a comment that mentions one
            m = WEB_META_RE.search(html)
            self.assertIsNotNone(m, html)
            self.assertEqual(m.group(1), server.web_version())
        self.assertEqual(json.loads(self.get("/api/web-version")), {"version": server.web_version()})


if __name__ == "__main__":
    unittest.main()
