"""Audit A7: every route refuses a Host that is not the room's own loopback name and port (DNS rebinding), and the
legitimate names still pass.

    python -m unittest room.tests.test_host_allowlist
"""
import http.client
import threading
import unittest
from unittest import mock

from room import steward
from room.server import make_server
from room.store import Store


class HostAllowlist(unittest.TestCase):
    def setUp(self):
        srv = make_server(Store(), "t", port=0)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.port = srv.server_address[1]

    def call(self, method, path, host, body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        self.addCleanup(c.close)
        c.putrequest(method, path, skip_host=True)
        c.putheader("Host", host)
        c.putheader("X-Room-Token", "t")
        c.putheader("Content-Length", str(len(body or b"")))
        c.endheaders(body)
        r = c.getresponse()
        return r.status, r.read()

    def test_a_foreign_host_is_421_on_get_and_post(self):
        for host in ("evil.test", f"evil.test:{self.port}", f"127.0.0.1:{self.port + 1}", "127.0.0.1", ""):
            for method, path in (("GET", "/"), ("GET", "/api/state"), ("POST", "/api/approve")):
                with self.subTest(host=host, route=f"{method} {path}"):
                    status, _ = self.call(method, path, host, b"{}" if method == "POST" else None)
                    self.assertEqual(status, 421)

    def test_the_loopback_names_on_the_port_pass(self):
        for host in (f"127.0.0.1:{self.port}", f"localhost:{self.port}", f"LOCALHOST:{self.port}"):
            with self.subTest(host=host):
                self.assertEqual(self.call("GET", "/api/state", host)[0], 200)

    def test_on_the_steward_room_localhost_serves_only_the_terminal_routes(self):
        local = f"localhost:{self.port}"
        with mock.patch.object(steward, "is_steward_room", return_value=True):
            for method, path, body in (("GET", "/", None), ("GET", "/web/index.html", None), ("GET", "/api/state", None), ("GET", "/events", None),
                                       ("HEAD", "/events", None),
                                       ("GET", "/api/terminals", None), ("POST", "/api/approve", b"{}")):
                with self.subTest(route=f"{method} {path}"):
                    self.assertEqual(self.call(method, path, local, body)[0], 421)
            for path in ("/terminal", "/terminal/a/xterm.js", "/terminal/a/../../web/index.html", "/api/terminal/open"):    # past the host gate: their own checks answer
                with self.subTest(route=path):
                    self.assertNotEqual(self.call("GET", path, local)[0], 421)
            self.assertEqual(self.call("GET", "/api/state", f"127.0.0.1:{self.port}")[0], 200)

    def test_on_the_steward_room_the_127_name_refuses_the_terminal_routes(self):
        with mock.patch.object(steward, "is_steward_room", return_value=True):
            for method, path in (("GET", "/terminal"), ("GET", "/terminal/a/xterm.js"), ("POST", "/api/terminal/open")):
                with self.subTest(route=f"{method} {path}"):
                    self.assertEqual(self.call(method, path, f"127.0.0.1:{self.port}", b"{}" if method == "POST" else None)[0], 421)

    def test_another_room_keeps_localhost_for_every_route(self):
        with mock.patch.object(steward, "is_steward_room", return_value=False):
            for path in ("/", "/api/state"):
                with self.subTest(route=path):
                    self.assertEqual(self.call("GET", path, f"localhost:{self.port}")[0], 200)


if __name__ == "__main__":
    unittest.main()
