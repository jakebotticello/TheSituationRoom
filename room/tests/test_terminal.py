"""orch#161 / P23-142: The owner's terminal. The host with a fake pseudoconsole, the routes' auth with red controls through a real server, and
one real ConPTY receipt (spawn, UTF-8, env scrub, resize, close and the job gone).

    python -m unittest room.tests.test_terminal
"""
import base64
import http.client
import json
import os
import queue
import subprocess
import threading
import time
import unittest
from unittest import mock

from room import shim, steward, terminal as host
from room.server import Handler, make_server
from room.store import Store
from room.writes import RoomError

TOKEN_HOST = "localhost"


class FakePty:
    """The PseudoConsole surface Terminals uses. `feed(b"...")` is the shell's output; `feed(b"")` is its console closing."""
    made = []

    def __init__(self, cols, rows):
        self.size, self.writes, self.q, self.spawned, self.ended, self.closed, self.pid = (cols, rows), [], queue.Queue(), None, False, False, 4242
        self.exited = False
        FakePty.made.append(self)

    def spawn(self, cmdline, cwd=None, env=None):
        self.spawned = (cmdline, cwd, env)

    def read(self):
        return self.q.get()

    def feed(self, data):
        self.exited = self.exited or data == b""            # the console closing is the shell leaving
        self.q.put(data)

    def write(self, data):
        self.writes.append(data)
        return len(data)

    def resize(self, cols, rows):
        self.size = (cols, rows)

    def end(self):
        self.ended = True
        self.q.put(b"")

    def wait(self, timeout=None):
        if not (self.exited or self.ended):
            time.sleep(min(timeout or 0.05, 0.05))
            return None
        return 0

    def close(self):
        self.closed = True


def terminals(rows=None, which=lambda name: f"C:/ps/{name}", environ=None):
    FakePty.made.clear()
    rows = [] if rows is None else rows
    return host.Terminals("C:/proj", lambda event, body, meta: rows.append((event, body, meta)), pty_class=FakePty, which=which, environ=environ), rows


class Host(unittest.TestCase):
    def test_it_starts_pwsh_first_in_the_project_dir_with_a_scrubbed_environment(self):
        t, rows = terminals(environ={"PATH": "p", "ROOM_ID": "x", "ROOM_PORT": "1", "TSAR_X": "y", "claude_code_entry": "z", "HOME": "h"})
        view = t.open(100, 30)
        [pty] = FakePty.made
        cmdline, cwd, env = pty.spawned
        self.assertEqual((cmdline, cwd, env), ("C:/ps/pwsh.exe -NoLogo", "C:/proj", {"PATH": "p", "HOME": "h"}))   # case-insensitive prefix drop
        self.assertEqual((view["attached"], view["cols"], view["rows"]), (False, 100, 30))
        self.assertEqual([r[0] for r in rows], ["terminal_open"])

    def test_it_falls_back_to_windows_powershell_and_refuses_when_there_is_none(self):
        t, _ = terminals(which=lambda name: None if name == "pwsh.exe" else f"C:/ps/{name}")
        t.open(80, 24)
        self.assertTrue(FakePty.made[0].spawned[0].startswith("C:/ps/powershell.exe"))
        t, _ = terminals(which=lambda name: None)
        with self.assertRaisesRegex(RoomError, "no PowerShell"):
            t.open(80, 24)
        self.assertEqual(FakePty.made, [])

    def test_a_start_failure_is_a_named_503_and_a_refused_row_and_the_pty_is_closed(self):
        t, rows = terminals()
        with mock.patch.object(FakePty, "spawn", side_effect=shim.ShimError("CreateProcessW failed")), self.assertRaisesRegex(RoomError, "would not start"):
            t.open(80, 24)
        self.assertTrue(FakePty.made[0].closed)
        self.assertEqual(rows[0][0], "terminal_refused")

    def test_a_second_open_attaches_and_never_starts_a_second_shell(self):
        t, rows = terminals()
        first = t.open(80, 24)
        again = t.open(120, 40)
        self.assertEqual((len(FakePty.made), again["session"], again["attached"]), (1, first["session"], True))
        self.assertEqual([r[0] for r in rows], ["terminal_open", "terminal_attach"])

    def test_sizes_are_bounded_and_named(self):
        t, _ = terminals()
        for cols, rows in ((19, 24), (401, 24), (80, 4), (80, 201), ("80", 24), (True, 24), (80, None)):
            with self.subTest(cols=cols, rows=rows), self.assertRaises(RoomError) as caught:
                t.open(cols, rows)
            self.assertEqual(caught.exception.status, 400)

    def stream(self, t, sid, cursor, n):
        gen, out = t.follow(sid, cursor), []
        for _ in range(n):
            out.append(next(gen))
        return out

    def test_output_streams_from_memory_with_a_cursor_and_a_first_read_resets(self):
        t, _ = terminals()
        sid = t.open(80, 24)["session"]
        pty = FakePty.made[0]
        pty.feed(b"hello")
        time.sleep(0.2)
        [(kind, body)] = self.stream(t, sid, None, 1)
        self.assertEqual((kind, body["reset"], body["cursor"]), ("out", True, 5))
        self.assertEqual(base64.b64decode(body["data"]), b"hello")
        pty.feed(b" world")
        [(kind, body)] = self.stream(t, sid, 5, 1)
        self.assertEqual((body["reset"], body["cursor"], base64.b64decode(body["data"])), (False, 11, b" world"))

    def test_the_ring_keeps_the_newest_bytes_and_a_cursor_behind_it_is_reset(self):
        t, _ = terminals()
        sid = t.open(80, 24)["session"]
        with mock.patch.object(host, "RING_BYTES", 8):
            FakePty.made[0].feed(b"0123456789ab")
            time.sleep(0.2)
        [(kind, body)] = self.stream(t, sid, 2, 1)
        self.assertEqual((body["reset"], body["cursor"], base64.b64decode(body["data"])), (True, 12, b"456789ab"))

    def test_a_cursor_past_the_end_or_not_an_integer_is_refused_before_streaming(self):
        t, _ = terminals()
        sid = t.open(80, 24)["session"]
        for bad in (-1, "3", 99):
            with self.subTest(cursor=bad), self.assertRaises(RoomError):
                t.follow(sid, bad)
        with self.assertRaises(RoomError) as caught:
            t.follow("nope", None)
        self.assertEqual(caught.exception.status, 404)

    def test_input_goes_in_as_utf8_and_the_echo_counts_bytes(self):
        t, _ = terminals()
        sid = t.open(80, 24)["session"]
        self.assertEqual(t.write(sid, "caf\u00e9\r"), {"bytes": 6})
        self.assertEqual(FakePty.made[0].writes, [b"caf\xc3\xa9\r"])
        for bad in ("", "x" * (host.IN_MAX + 1), b"raw", 5, None):
            with self.subTest(bad=repr(bad)[:20]), self.assertRaises(RoomError):
                t.write(sid, bad)

    def test_a_short_pipe_write_is_finished_and_a_stalled_one_fails_loud_with_the_count(self):
        t, _ = terminals()
        sid = t.open(80, 24)["session"]
        pty, real = FakePty.made[0], FakePty.write
        pty.write = lambda data: real(pty, data[:3])           # the pipe takes three bytes at a time
        self.assertEqual(t.write(sid, "abcdefgh"), {"bytes": 8})
        self.assertEqual(b"".join(pty.writes), b"abcdefgh")
        calls = []
        pty.write = lambda data: (calls.append(data), 4 if len(calls) == 1 else 0)[1]
        with self.assertRaises(RoomError) as caught:
            t.write(sid, "abcdefgh")
        self.assertEqual(caught.exception.status, 502)
        self.assertIn("took 4 of 8 bytes", str(caught.exception))

    def test_a_lone_surrogate_is_a_named_400_and_a_console_that_will_not_be_made_is_a_named_503_with_a_row(self):
        t, rows = terminals()
        sid = t.open(80, 24)["session"]
        with self.assertRaises(RoomError) as caught:
            t.write(sid, "a" + chr(0xDC80))
        self.assertEqual(caught.exception.status, 400)

        def refuse(cols, rows_):
            raise host.shim.ShimError("CreatePseudoConsole failed")
        t2, rows2 = terminals()
        t2._pty = refuse
        with self.assertRaises(RoomError) as caught:
            t2.open(80, 24)
        self.assertEqual(caught.exception.status, 503)
        self.assertEqual([r[0] for r in rows2], ["terminal_refused"])

    def test_close_leaves_the_handles_to_the_closer_and_a_shell_that_exits_on_its_own_closes_them_itself(self):
        class SlowEnd(FakePty):
            def end(self):
                super().end()
                time.sleep(0.3)                                 # the pump wakes now; it must not close while end() still runs
                self.closed_during_end = self.closed
        t, _ = terminals()
        t._pty = SlowEnd
        sid = t.open(80, 24)["session"]
        pty = SlowEnd.made[0]
        self.assertEqual(t.close(sid)["ended"]["reason"], "closed")
        self.assertIs(pty.closed_during_end, False)
        self.assertTrue(pty.closed)
        t, _ = terminals()
        sid = t.open(80, 24)["session"]
        FakePty.made[0].feed(b"")
        deadline = time.time() + 5
        while time.time() < deadline and not FakePty.made[0].closed:
            time.sleep(0.02)
        self.assertTrue(FakePty.made[0].closed)
        self.assertEqual(t.close(sid)["ended"]["reason"], "exited")

    def test_stop_claims_the_end_under_the_same_lock_as_the_pump_and_close(self):
        class Counting(FakePty):
            ends = 0

            def end(self):
                Counting.ends += 1
                super().end()
        # stop first: it ends the shell once and leaves the handles to the process exit
        t, _ = terminals()
        t._pty = Counting
        t.open(80, 24)
        Counting.ends = 0
        t.stop()
        deadline = time.time() + 5
        while time.time() < deadline and t._session.end is None:
            time.sleep(0.02)
        self.assertEqual((Counting.ends, t._session.end["reason"], Counting.made[-1].closed), (1, "closed", False))
        # the shell leaving first: the watcher ends it once, the pump has nothing left to claim, and a later stop() does not touch the handles
        t, _ = terminals()
        t._pty = Counting
        t.open(80, 24)
        Counting.ends = 0
        Counting.made[-1].feed(b"")
        deadline = time.time() + 5
        while time.time() < deadline and not Counting.made[-1].closed:
            time.sleep(0.02)
        self.assertTrue(Counting.made[-1].closed)
        before = Counting.ends
        t.stop()
        self.assertEqual((Counting.ends, t._session.end["reason"]), (before, "exited"))

    def test_close_ends_the_shell_and_a_later_write_is_a_409_and_the_end_row_has_counts_only(self):
        t, rows = terminals()
        sid = t.open(80, 24)["session"]
        FakePty.made[0].feed(b"secret output")
        t.write(sid, "secret input")
        time.sleep(0.2)
        out = t.close(sid)
        self.assertEqual(out["ended"], {"reason": "closed", "exit": 0})
        self.assertTrue(FakePty.made[0].ended)
        with self.assertRaises(RoomError) as caught:
            t.write(sid, "x")
        self.assertEqual(caught.exception.status, 409)
        deadline = time.time() + 5
        while time.time() < deadline and not any(r[0] == "terminal_end" for r in rows):
            time.sleep(0.05)
        end = [r for r in rows if r[0] == "terminal_end"][0]
        self.assertEqual((end[2]["bytes_in"], end[2]["bytes_out"], end[2]["reason"]), (12, 13, "closed"))
        blob = json.dumps(rows)
        self.assertNotIn("secret", blob)

    def test_a_shell_that_exits_is_reported_as_exited_and_a_new_open_starts_a_fresh_one(self):
        t, _ = terminals()
        first = t.open(80, 24)["session"]
        FakePty.made[0].feed(b"")
        events = list(t.follow(first, None))
        self.assertEqual(events[-1], ("end", {"reason": "exited", "exit": 0}))
        second = t.open(80, 24)
        self.assertEqual((second["attached"], second["session"] != first, len(FakePty.made)), (False, True, 2))

    def test_the_token_is_a_secret_compared_constant_time_and_never_in_a_row(self):
        t, rows = terminals()
        self.assertTrue(t.check(t.token))
        for bad in ("", t.token[:-1], t.token + "x", None, 5, b"x"):
            self.assertFalse(t.check(bad))
        t.open(80, 24)
        t.refuse("token")
        t.refuse("token")                                    # one row a minute per reason
        self.assertEqual([r[0] for r in rows].count("terminal_refused"), 1)
        self.assertNotIn(t.token, json.dumps(rows))


class Routes(unittest.TestCase):
    """The real handler on a real socket, a fake pseudoconsole behind it. `frame` stands for peer.frame_owned."""

    def setUp(self):
        self.rows = []
        srv = make_server(Store(), "roomtoken", port=0)
        self.port = srv.server_address[1]
        FakePty.made.clear()
        srv._terminals = host.Terminals("C:/proj", lambda e, b, m: self.rows.append((e, b, m)), pty_class=FakePty, which=lambda n: f"C:/ps/{n}", environ={})
        self.terms = srv._terminals
        self.frame = [True]
        for p in (mock.patch.object(steward, "is_steward_room", return_value=True), mock.patch.object(Handler, "_from_frame", lambda h: self.frame[0])):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, daemon=True).start()

    def req(self, method, path, headers=None, body=None, host_name=TOKEN_HOST):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        self.addCleanup(c.close)
        raw = b"" if body is None else json.dumps(body).encode("utf-8")
        c.putrequest(method, path, skip_host=True)
        for k, v in {"Host": f"{host_name}:{self.port}", "Content-Length": str(len(raw)), **(headers or {})}.items():
            c.putheader(k, v)
        c.endheaders(raw)
        r = c.getresponse()
        return r.status, r.read().decode("utf-8", "replace"), r

    def good(self, **over):
        return {"X-Terminal-Token": self.terms.token, "Origin": f"http://localhost:{self.port}", "Sec-Fetch-Site": "same-origin", **over}

    PAGE = {"Sec-Fetch-Dest": "iframe", "Sec-Fetch-Site": "cross-site"}

    def test_the_page_goes_only_to_an_iframe_navigation_from_a_frame_owned_peer_and_carries_the_policy(self):
        status, text, r = self.req("GET", "/terminal", self.PAGE)
        self.assertEqual(status, 200)
        self.assertIn(f'<meta name="terminal-token" content="{self.terms.token}">', text)
        csp = r.getheader("Content-Security-Policy")
        self.assertIn("script-src 'self'", csp)
        self.assertIn("style-src 'self' 'unsafe-inline'", csp)
        self.assertIn(f"frame-ancestors http://127.0.0.1:{self.port}", csp)
        for name, headers, ok_frame in (("a script fetch", {"Sec-Fetch-Dest": "empty", "Sec-Fetch-Site": "cross-site"}, True),
                                        ("no fetch metadata", {}, True), ("the same site", {"Sec-Fetch-Dest": "iframe", "Sec-Fetch-Site": "same-origin"}, True),
                                        ("a non-frame peer", self.PAGE, False)):
            with self.subTest(name):
                self.frame[0] = ok_frame
                status, text, _ = self.req("GET", "/terminal", headers)
                self.assertEqual(status, 403)
                self.assertNotIn(self.terms.token, text)
        self.frame[0] = True
        self.assertEqual(self.req("GET", "/terminal", self.PAGE, host_name="127.0.0.1")[0], 421)     # the cockpit's own name never gets it

    def test_a_post_needs_the_terminal_token_the_exact_localhost_origin_and_a_frame_owned_peer(self):
        body = {"cols": 80, "rows": 24}
        cases = (("no token", {k: v for k, v in self.good().items() if k != "X-Terminal-Token"}),
                 ("a wrong token", self.good(**{"X-Terminal-Token": "nope"})),
                 ("the room token only", {"X-Room-Token": "roomtoken", "Origin": f"http://localhost:{self.port}"}),
                 ("the room token and the right Origin", self.good(**{"X-Terminal-Token": "roomtoken"})),
                 ("the cockpit's Origin", self.good(Origin=f"http://127.0.0.1:{self.port}")),
                 ("no Origin", {k: v for k, v in self.good().items() if k != "Origin"}),
                 ("a cross-site fetch", self.good(**{"Sec-Fetch-Site": "cross-site"})))
        for name, headers in cases:
            with self.subTest(name):
                self.assertEqual(self.req("POST", "/api/terminal/open", headers, body)[0], 403)
        self.frame[0] = False
        self.assertEqual(self.req("POST", "/api/terminal/open", self.good(), body)[0], 403)
        self.frame[0] = True
        self.assertEqual(self.req("POST", "/api/terminal/open", self.good(), body, host_name="127.0.0.1")[0], 421)
        self.assertEqual(FakePty.made, [])                             # nothing above started a shell
        status, text, _ = self.req("POST", "/api/terminal/open", self.good(), body)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(text)["attached"], False)

    def test_refusals_leave_a_reason_row_and_never_the_token_or_a_header_value(self):
        self.req("POST", "/api/terminal/open", self.good(**{"X-Terminal-Token": "guess-1"}), {"cols": 80, "rows": 24})
        self.req("POST", "/api/terminal/open", self.good(Origin="http://evil.test"), {"cols": 80, "rows": 24})
        refused = [r for r in self.rows if r[0] == "terminal_refused"]
        self.assertEqual(sorted(r[2]["reason"] for r in refused), ["origin", "token"])
        blob = json.dumps(self.rows)
        self.assertNotIn("guess-1", blob)
        self.assertNotIn("evil.test", blob)
        self.assertNotIn(self.terms.token, blob)

    def test_each_post_takes_exactly_its_keys_and_names_an_unhandled_one(self):
        sid = json.loads(self.req("POST", "/api/terminal/open", self.good(), {"cols": 80, "rows": 24})[1])["session"]
        for verb, body in (("open", {"cols": 80, "rows": 24, "x": 1}), ("in", {"session": sid, "data": "a", "enter": True}),
                           ("resize", {"session": sid, "cols": 90}), ("close", {"session": sid, "force": True})):
            with self.subTest(verb):
                status, text, _ = self.req("POST", f"/api/terminal/{verb}", self.good(), body)
                self.assertEqual(status, 400)
                self.assertIn("takes exactly", text)
        status, text, _ = self.req("POST", "/api/terminal/in", self.good(), {"session": sid, "data": "ls\r"})
        self.assertEqual((status, json.loads(text)), (200, {"bytes": 3}))
        self.assertEqual(self.req("POST", "/api/terminal/rm", self.good(), {})[0], 404)

    def test_the_output_stream_needs_the_token_a_same_origin_fetch_and_a_frame_owned_peer(self):
        sid = self.terms.open(80, 24)["session"]
        FakePty.made[0].feed(b"hi")
        time.sleep(0.2)
        path = f"/api/terminal/out?session={sid}"
        no_site = {k: v for k, v in self.good().items() if k not in ("Origin", "Sec-Fetch-Site")}
        for name, headers in (("no token", {"Sec-Fetch-Site": "same-origin"}), ("no fetch metadata", no_site),
                              ("cross-site", {"X-Terminal-Token": self.terms.token, "Sec-Fetch-Site": "cross-site"})):
            with self.subTest(name):
                self.assertEqual(self.req("GET", path, headers)[0], 403)
        self.assertEqual(self.req("GET", path.replace(sid, "nope"), {"X-Terminal-Token": self.terms.token, "Sec-Fetch-Site": "same-origin"})[0], 404)
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        self.addCleanup(c.close)
        c.putrequest("GET", path, skip_host=True)
        for k, v in {"Host": f"localhost:{self.port}", "X-Terminal-Token": self.terms.token, "Sec-Fetch-Site": "same-origin"}.items():
            c.putheader(k, v)
        c.endheaders()
        r = c.getresponse()
        self.assertEqual((r.status, r.getheader("Content-Type").split(";")[0]), (200, "text/event-stream"))
        first = r.fp.readline() + r.fp.readline() + r.fp.readline()
        self.assertIn(b"event: out", first)
        self.assertIn(b'"reset": true', first)

    def test_assets_are_a_fixed_list_by_name_and_other_hosts_and_rooms_get_nothing(self):
        for name in host.ASSETS:
            with self.subTest(name):
                self.assertEqual(self.req("GET", f"/terminal/a/{name}")[0], 200)
        for bad in ("../room.css", "..%5Croom.css", "terminal.html", "xterm.js.map", ""):
            with self.subTest(bad):
                self.assertEqual(self.req("GET", f"/terminal/a/{bad}")[0], 404)
        self.assertEqual(self.req("GET", "/terminal/a/xterm.js", host_name="127.0.0.1")[0], 421)
        with mock.patch.object(steward, "is_steward_room", return_value=False):
            self.assertEqual(self.req("GET", "/terminal", self.PAGE)[0], 404)
            self.assertEqual(self.req("POST", "/api/terminal/open", self.good(), {"cols": 80, "rows": 24})[0], 404)


@unittest.skipUnless(os.name == "nt", "ConPTY is Windows only")
class RealConPty(unittest.TestCase):
    """The host receipt (orch#161): a real PowerShell on a real pseudoconsole through Terminals. UTF-8 both ways, the scrubbed environment,
    a resize that lands, and a close that ends the shell and its job."""

    def run_until(self, t, sid, marker, seconds=40):
        seen, cursor, deadline = b"", None, time.time() + seconds
        gen = t.follow(sid, cursor)
        for kind, body in gen:
            if kind == "out":
                seen += base64.b64decode(body["data"])
                if marker in seen:
                    return seen
            if time.time() > deadline or kind == "end":
                break
        self.fail(f"{marker!r} never arrived; saw {seen[-300:]!r}")

    def test_a_real_shell_speaks_utf8_drops_the_room_environment_resizes_and_dies_on_close(self):
        env = {**os.environ, "ROOM_PROBE_SECRET": "must-not-reach-the-shell", "KEEP_ME": "kept"}
        t = host.Terminals(os.getcwd(), lambda *a: None, environ=env)
        sid = t.open(100, 30)["session"]
        pid = t._session.pty.pid
        try:
            t.write(sid, "Write-Output ('A' + [char]0x00e9 + 'Z'); Write-Output ('E=' + $env:ROOM_PROBE_SECRET + '|' + $env:KEEP_ME)\r")
            seen = self.run_until(t, sid, b"E=|kept")
            self.assertIn("A\u00e9Z".encode("utf-8"), seen)
            self.assertNotIn(b"must-not-reach-the-shell", seen.replace(b"ROOM_PROBE_SECRET", b""))
            t.resize(sid, 120, 40)
            t.write(sid, "Write-Output ('SIZE=' + $Host.UI.RawUI.WindowSize.Width + 'x' + $Host.UI.RawUI.WindowSize.Height)\r")
            seen = self.run_until(t, sid, b"SIZE=120x40")
            self.assertTrue(shim.alive(pid, t._session.pty.created))
        finally:
            ended = t.close(sid)["ended"]
        self.assertEqual(ended["reason"], "closed")
        deadline = time.time() + 10
        while time.time() < deadline and shim.alive(pid):
            time.sleep(0.1)
        self.assertFalse(shim.alive(pid))

    def test_typing_exit_ends_the_session_on_its_own(self):
        # Fable F1 (room:668877): the pump must see the shell leave without a close(); the receipt for the EOF assumption.
        t = host.Terminals(os.getcwd(), lambda *a: None, environ=dict(os.environ))
        sid = t.open(100, 30)["session"]
        try:
            t.write(sid, "exit 7" + chr(13))
            deadline = time.time() + 30
            while time.time() < deadline and t._session.end is None:
                time.sleep(0.1)
            self.assertIsNotNone(t._session.end, "the shell exited but the session never ended")
            self.assertEqual(t._session.end, {"reason": "exited", "exit": 7})
        finally:
            t.close(sid)


if __name__ == "__main__":
    unittest.main()
