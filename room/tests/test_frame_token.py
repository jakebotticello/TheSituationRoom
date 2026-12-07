"""The owner 938810: the cockpit page carries the room token for any plain loopback GET, with no peer-process test (the terminal gates stay
frame-only, test_terminal). Both token paths (`/` and /web/*.html) inject it; an old token is still refused.

    python -m unittest room.tests.test_frame_token
"""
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
TOKEN = "fresh-token-for-the-page"
PAGES = ("/", "/web/index.html", "/web/panel.html")


class PageToken(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        web = pathlib.Path(tmp.name)
        for name in ("index.html", "panel.html"):
            (web / name).write_text('<!doctype html><head><!-- <meta name="room-token"> goes here --></head>', encoding="utf-8")
        patch = mock.patch.object(config, "WEB_DIR", web)
        patch.start()
        self.addCleanup(patch.stop)
        self.srv = server.make_server(Store(), TOKEN, port=0)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def page(self, path):
        with urllib.request.urlopen(f"http://127.0.0.1:{self.srv.server_address[1]}{path}") as r:
            return COMMENT_RE.sub("", r.read().decode("utf-8"))      # elements only, never a comment that mentions one (§0.1)

    def test_a_plain_loopback_get_carries_the_token_on_the_root_and_on_static_html(self):
        for path in PAGES:
            html = self.page(path)
            self.assertEqual(html.count(f'<meta name="room-token" content="{TOKEN}">'), 1, path)
            self.assertIn('name="room-web"', html, path)
            self.assertEqual(html.count(f'<meta name="room-zone" content="{config.TIME_ZONE}">'), 1, path)      # P49-23: time.js reads the zone from here

    def test_the_zone_meta_follows_the_machines_zone(self):
        with mock.patch.object(config, "TIME_ZONE", "America/Los_Angeles"):
            for path in PAGES:
                self.assertEqual(self.page(path).count('<meta name="room-zone" content="America/Los_Angeles">'), 1, path)

    def test_the_peer_process_is_not_consulted(self):
        def boom(*a):
            raise AssertionError("the page must not ask who is on the other end")
        with mock.patch.object(server.peer, "owner_pid", boom), mock.patch.object(server.peer, "frame_owned", boom):
            self.assertIn(TOKEN, self.page("/"))

    def test_an_old_token_is_refused_and_the_current_one_is_not(self):
        url = f"http://127.0.0.1:{self.srv.server_address[1]}/api/approvals/overrules"
        for token, code in (("the-token-before-rotation", 403), (TOKEN, 503)):     # 503: approvals are off in this bare server, past the auth gate
            with self.assertRaises(urllib.error.HTTPError) as cm:
                urllib.request.urlopen(urllib.request.Request(url, headers={"X-Room-Token": token}))
            self.assertEqual(cm.exception.code, code, token)


if __name__ == "__main__":
    unittest.main()
