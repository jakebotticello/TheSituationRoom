"""P19 credential path (probe_cx room:196023; REV room:195554; oc room:196035): every Python client of the room sends its
bearer through room.local_http, which names the local room only, uses no proxy and follows no redirect.

    python -m unittest room.tests.test_local_http
"""
import http.client
import http.server
import io
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

from room import guest, hook_batch, hook_posttooluse, hook_pretooluse, local_http


class Recorder(http.server.BaseHTTPRequestHandler):
    """Records each request (path, Authorization); answers `redirect_to` as a 302 when its server has one, else a decision."""

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.server.seen.append((self.path, self.headers.get("Authorization")))
        if self.server.redirect_to:
            self.send_response(self.server.redirect_code)
            self.send_header("Location", self.server.redirect_to + self.path)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = b'{"decision":"allow","reason":"ok"}'
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST

    def log_message(self, *a):
        pass


class Rig(unittest.TestCase):
    def serve(self, redirect_to=None):
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Recorder)
        srv.seen, srv.redirect_to, srv.redirect_code = [], redirect_to, 302
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close()))
        return srv

    @staticmethod
    def origin(srv):
        return f"http://127.0.0.1:{srv.server_address[1]}"

    def room_and_target(self):
        """(a room that redirects every POST, the other-origin server it points at): the target must see nothing."""
        target = self.serve()
        return self.serve(redirect_to=self.origin(target)), target

    def req(self, url, route="/api/approve"):
        return urllib.request.Request(url + route, data=b"{}", method="POST",
                                      headers={"Authorization": "Bearer secret", "X-Room-Chair": "c1"})


class Check(unittest.TestCase):
    def test_only_the_numeric_local_http_origin_with_a_port_passes(self):
        for good in ("http://127.0.0.1:8787/api/approve", "http://127.0.0.1:1/x", "http://127.0.0.1:65535/guest/mcp"):
            self.assertEqual(local_http.check(good), good)
        for bad in ("", "not a url", "http://room:8787/", "http://localhost:8787/", "http://127.0.0.2:8787/", "https://127.0.0.1:8787/",
                    "http://127.0.0.1/api", "http://127.0.0.1:0/api", "http://127.0.0.1:99999/api", "http://127.0.0.1:x/api",
                    "http://u:p@127.0.0.1:8787/", "http://127.0.0.1@evil.example:8787/", "http://127.0.0.1:8787/a?b=1",
                    "http://127.0.0.1:8787/a#f", "http://127.0.0.1.evil.example:8787/", "ftp://127.0.0.1:8787/", "file:///x"):
            with self.subTest(url=bad), self.assertRaises(local_http.BadRoomURL):
                local_http.check(bad)

    def test_a_bad_url_is_refused_before_any_connection(self):
        with mock.patch.object(local_http._OPENER, "open") as opened:
            with self.assertRaises(local_http.BadRoomURL):
                local_http.open_local(urllib.request.Request("http://evil.example:80/x", data=b"{}"), 1)
        opened.assert_not_called()


class Transport(Rig):
    def test_a_redirect_gets_no_second_request_and_no_bearer_at_its_target(self):
        room, target = self.room_and_target()
        for code in (301, 302, 303, 307, 308):
            room.redirect_code = code
            with self.subTest(code=code):
                with self.assertRaises(urllib.error.HTTPError) as cm:
                    local_http.open_local(self.req(self.origin(room)), 5)
                self.assertEqual(cm.exception.code, code)
        self.assertEqual(target.seen, [])                                   # nothing at the other origin, ever
        self.assertTrue(room.seen and all(auth == "Bearer secret" for _, auth in room.seen))

    def test_a_system_proxy_never_sees_the_request(self):
        room, proxy = self.serve(), self.serve()
        with mock.patch.dict(os.environ, {"HTTP_PROXY": self.origin(proxy), "http_proxy": self.origin(proxy)}):
            with local_http.open_local(self.req(self.origin(room)), 5) as r:
                self.assertEqual(json.loads(r.read())["decision"], "allow")
        self.assertEqual((len(room.seen), proxy.seen), (1, []))

    def test_get_local_appends_only_the_urlencoded_params_to_a_checked_base_and_sends_the_bearer(self):
        room = self.serve()
        with local_http.get_local(self.origin(room) + "/api/letters", {"delivery_id": "a b&c", "dest_tag": "t"},
                                  {"Authorization": "Bearer secret"}, 5) as r:
            self.assertEqual(r.status, 200)
        self.assertEqual(room.seen, [("/api/letters?delivery_id=a+b%26c&dest_tag=t", "Bearer secret")])

    def test_get_local_still_refuses_a_query_or_foreign_origin_in_the_base_before_any_connection(self):
        with mock.patch.object(local_http._OPENER, "open") as opened:
            for bad in ("http://127.0.0.1:8780/api/letters?x=1", "http://127.0.0.1:8780/api/letters#f", "http://evil.example:80/x"):
                with self.subTest(url=bad), self.assertRaises(local_http.BadRoomURL):
                    local_http.get_local(bad, {"a": "b"}, {}, 1)
        opened.assert_not_called()

    def test_get_local_gets_no_second_request_on_a_redirect(self):
        room, target = self.room_and_target()
        with self.assertRaises(urllib.error.HTTPError):
            local_http.get_local(self.origin(room) + "/api/letters", {"a": "b"}, {"Authorization": "Bearer secret"}, 5)
        self.assertEqual(target.seen, [])

    def test_answer_gives_the_status_and_body_and_reads_an_http_error_as_one(self):
        room = self.serve()
        status, body = local_http.answer(lambda: local_http.open_local(self.req(self.origin(room)), 5))
        self.assertEqual((status, json.loads(body)["decision"]), (200, "allow"))
        redirecting, target = self.room_and_target()
        self.assertEqual(local_http.answer(lambda: local_http.open_local(self.req(self.origin(redirecting)), 5)), (302, b""))
        self.assertEqual(target.seen, [])

    def test_the_room_answers_once_through_it(self):
        room = self.serve()
        with local_http.open_local(self.req(self.origin(room)), 5) as r:
            self.assertEqual(r.status, 200)
        self.assertEqual(len(room.seen), 1)


class Identity(unittest.TestCase):
    """identity(port, timeout): a dict, None ONLY for a refused connection, anything else raises (oc#289 F1)."""

    def ask(self, **patch):
        with mock.patch.object(local_http, "open_local", **patch):
            return local_http.identity(8787, 2)

    def test_a_room_answers_with_its_object(self):
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = b'{"room_id": "tsar"}'
        seen = mock.Mock(return_value=response)
        self.assertEqual(self.ask(new=seen), {"room_id": "tsar"})
        req, timeout = seen.call_args.args
        self.assertEqual((req.full_url, timeout), ("http://127.0.0.1:8787/api/identity", 2))

    def test_none_only_for_a_refused_connection(self):
        refused = ConnectionRefusedError(10061, "refused")
        for err in (refused, urllib.error.URLError(refused)):
            self.assertIsNone(self.ask(side_effect=err))
        for err in (TimeoutError("t"), urllib.error.URLError("no route"), OSError("reset")):
            with self.assertRaises(OSError):
                self.ask(side_effect=err)

    def test_a_non_http_answer_raises_oserror(self):
        with self.assertRaises(OSError):
            self.ask(side_effect=http.client.BadStatusLine("garbage"))

    def test_a_body_that_is_not_an_object_raises(self):
        for body in (b"null", b"[]", b"7", b"not json"):
            response = mock.MagicMock()
            response.__enter__.return_value.read.return_value = body
            with self.assertRaises(ValueError):
                self.ask(return_value=response)

    def test_a_bad_port_raises_before_any_connection(self):
        with self.assertRaises(local_http.BadRoomURL):
            local_http.identity(None, 2)


class Clients(Rig):
    """Each bearer client, against a room that redirects: one send to the room, nothing at the target, a named refusal."""

    def env(self, room):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        return mock.patch.dict(os.environ, {"ROOM_URL": self.origin(room), "ROOM_ID": "tsar", "ROOM_CHAIR": "c1", "ROOM_CHAIR_TOKEN": "secret",
                                            "ROOM_CHAIR_DIR": d.name})

    def test_pretooluse_denies_a_redirect_and_sends_nothing_further(self):
        room, target = self.room_and_target()
        stdin = io.TextIOWrapper(io.BytesIO(b'{"tool_name":"Read","tool_input":{}}'), encoding="utf-8")
        with (self.env(room), mock.patch.object(hook_pretooluse.sys, "stdin", stdin),
              mock.patch.object(hook_pretooluse.sys, "stdout", io.StringIO()) as out,
              mock.patch.object(hook_pretooluse.sys, "stderr", io.StringIO())):
            self.assertEqual(hook_pretooluse.main(), 0)
        verdict = json.loads(out.getvalue())["hookSpecificOutput"]
        self.assertEqual(verdict["permissionDecision"], "deny")
        self.assertIn("did not prove itself", verdict["permissionDecisionReason"])      # the redirect met the proof challenge: no proof, no bearer
        self.assertEqual((len(room.seen), target.seen), (1, []))
        self.assertNotIn("secret", repr(room.seen))

    def test_posttooluse_and_batch_send_once_and_follow_nothing(self):
        room, target = self.room_and_target()
        with self.env(room), self.assertRaises(hook_batch.RoomCallError) as refused:
            hook_batch.post("posttool", {})
        self.assertEqual(refused.exception.kind, "refused")
        with (self.env(room), mock.patch.object(hook_posttooluse.sys, "stdin", io.StringIO("{}")),
              mock.patch.object(hook_posttooluse.sys, "stdout", io.StringIO()),
              mock.patch.object(hook_posttooluse.sys, "stderr", io.StringIO())):
            self.assertEqual(hook_posttooluse.main(), 0)
        self.assertEqual((len(room.seen), target.seen), (2, []))
        self.assertNotIn("secret", repr(room.seen))

    def test_guest_relays_once_and_follows_nothing(self):
        room, target = self.room_and_target()
        out = guest.relay(json.dumps({"jsonrpc": "2.0", "id": 7, "method": "ping"}), "cowork", "secret",
                          self.origin(room) + "/guest/mcp", "tsar")
        self.assertIn("was not sent", json.loads(out)["error"]["message"])       # the proof challenge was redirected: no proof, no token
        self.assertEqual(([path for path, _ in room.seen], target.seen), (["/guest/prove"], []))
        self.assertNotIn("secret", repr(room.seen))

    def test_guest_refuses_a_remote_endpoint_without_sending(self):
        out = guest.relay(json.dumps({"jsonrpc": "2.0", "id": 7, "method": "ping"}), "cowork", "secret",
                          "http://evil.example:80/guest/mcp", "tsar")
        self.assertIn("refused, nothing sent", json.loads(out)["error"]["message"])


if __name__ == "__main__":
    unittest.main()
