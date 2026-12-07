"""orch#53 S3: the stdio forwarder against the real switchboard route. The credential never reaches the client's stdout or stderr, two
forwarders share no session, a session lost on the server is re-initialized once and the original call is answered with an error and
never replayed, and every refusal the forwarder cannot relay as JSON-RPC becomes a named -32000 error with the request's id."""
import http.server
import io
import json
import pathlib
import socket
import tempfile
import threading
from unittest import mock

from room import canon_serve, canon_sessions, canon_stdio, canon_trust, switchboard_canon
from room.tests import test_canon_serve as fixture
from room.tests import test_switchboard_canon as server

INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "clientInfo": {"name": "codex"}}}
BOOT = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "boot", "arguments": {"project": "proj"}}}


class Forward(server.Server):
    def start(self, canon=True):
        srv = super().start(canon)
        tmp = pathlib.Path(tempfile.mkdtemp())
        config = tmp / "canon_sources.json"
        config.write_text(json.dumps(fixture.build_tree(tmp)), encoding="utf-8")
        for name, value in (("CONFIG", config), ("LOG", tmp / "log")):
            patch = mock.patch.object(canon_serve, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        canon_serve._cache.update(mtime=None, data=None)
        return srv

    def forwarder(self, port=None):
        self.out, self.err = io.StringIO(), io.StringIO()
        return canon_stdio.Forwarder(port or self.port, self.out, self.err)

    def send(self, forwarder, message):
        before = len(self.out.getvalue().splitlines())
        forwarder.forward(json.dumps(message))
        lines = self.out.getvalue().splitlines()[before:]
        return [json.loads(line) for line in lines]

    def seen(self, forwarder):
        return switchboard_canon.STORE.get(forwarder.sid)["seen"]

    def test_the_credential_is_kept_but_never_shown_and_the_session_works(self):
        self.start()
        forwarder = self.forwarder()
        (answer,) = self.send(forwarder, INIT)
        self.assertEqual(answer["id"], 1)
        self.assertNotIn("_meta", answer["result"])
        self.assertTrue(forwarder.sid and forwarder.credential)
        (booted,) = self.send(forwarder, BOOT)
        self.assertFalse(booted["result"]["isError"])
        self.assertIn(f"SESSION ID: {forwarder.sid}", booted["result"]["content"][0]["text"])
        self.assertTrue(self.seen(forwarder))
        self.assertNotIn(forwarder.credential, self.out.getvalue() + self.err.getvalue())
        self.assertEqual(switchboard_canon.STORE.get(forwarder.sid)["instance"], "codex")

    def test_two_forwarders_share_no_session_or_state(self):
        self.start()
        first, second = self.forwarder(), self.forwarder()
        self.send(first, INIT)
        self.send(second, INIT)
        self.send(first, BOOT)
        self.assertNotEqual((first.sid, first.credential), (second.sid, second.credential))
        self.assertTrue(self.seen(first))
        self.assertFalse(self.seen(second))

    def test_a_notification_prints_nothing_and_a_call_before_initialize_runs_as_a_read(self):
        self.start()
        forwarder = self.forwarder()
        self.assertEqual(self.send(forwarder, {"jsonrpc": "2.0", "method": "notifications/initialized"}), [])
        (answer,) = self.send(forwarder, {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "now", "arguments": {}}})
        self.assertFalse(answer["result"]["isError"])
        (refused,) = self.send(forwarder, BOOT)
        self.assertEqual((refused["id"], refused["error"]["code"]), (2, -32001))

    def test_a_lost_session_initializes_once_and_the_original_call_is_answered_with_an_error_not_replayed(self):
        self.start()
        forwarder = self.forwarder()
        self.send(forwarder, INIT)
        old = forwarder.sid
        with mock.patch.object(switchboard_canon.STORE, "check", return_value="unknown"):
            (answer,) = self.send(forwarder, BOOT)
        self.assertEqual(answer["id"], 2)
        message = answer["error"]["message"]
        self.assertTrue(answer["error"]["code"] == -32000 and "NOT retried" in message and "boot and anchor_set again" in message)
        self.assertNotEqual(forwarder.sid, old)
        self.assertIn(forwarder.sid, message)
        self.assertFalse(self.seen(forwarder))                                          # the boot was never run on the new session
        self.assertNotIn(forwarder.credential, self.out.getvalue() + self.err.getvalue())
        (booted,) = self.send(forwarder, BOOT)                                          # the new session is usable
        self.assertFalse(booted["result"]["isError"])

    def expire(self, sid):
        """Make `sid` truly gone from the store, not a mocked check: its verifier removed (a deleted session)."""
        with switchboard_canon.STORE.lock:
            switchboard_canon.STORE._load()
            switchboard_canon.STORE.verifiers.pop(sid)
        self.assertIsNone(switchboard_canon.STORE.proof_key(sid))

    def test_a_session_that_really_expired_is_replaced_once_and_the_original_call_is_not_replayed(self):
        """F1 (revw2 812016): a real expiry (the store's clock past TTL), so proof_key is None and the prove answer is the fixed 403."""
        self.start()
        forwarder = self.forwarder()
        self.send(forwarder, INIT)
        old, credential = forwarder.sid, forwarder.credential
        later = switchboard_canon.STORE.clock() + canon_sessions.TTL + 1
        with (mock.patch.object(switchboard_canon.STORE, "clock", lambda: later),
              mock.patch.object(canon_stdio.attest, "request", wraps=canon_stdio.attest.request) as sent):
            self.assertIsNone(switchboard_canon.STORE.proof_key(old))
            (answer,) = self.send(forwarder, BOOT)
            (booted,) = self.send(forwarder, BOOT)
        self.assertEqual((answer["id"], answer["error"]["code"]), (2, -32000))
        message = answer["error"]["message"]
        self.assertTrue("could not be proved" in message and "NOT retried" in message and "expired" not in message)
        self.assertNotEqual(forwarder.sid, old)
        self.assertNotIn(credential, self.out.getvalue() + self.err.getvalue())
        self.assertFalse(booted["result"]["isError"])                                   # the new session is usable, and only the next call booted it
        self.assertEqual([call.kwargs["direction"] for call in sent.call_args_list],
                         [canon_stdio.attest.CANON_SESSION, canon_stdio.attest.CANON_INIT, canon_stdio.attest.CANON_SESSION])    # one recovery
        self.assertEqual(len([line for line in self.out.getvalue().splitlines() if '"id": 2' in line]), 2)      # one error, then one real answer

    def test_a_deleted_session_is_replaced_the_same_way(self):
        self.start()
        forwarder = self.forwarder()
        self.send(forwarder, INIT)
        old = forwarder.sid
        self.expire(old)
        (answer,) = self.send(forwarder, BOOT)
        self.assertIn("could not be proved", answer["error"]["message"])
        self.assertNotEqual(forwarder.sid, old)
        self.assertFalse(self.seen(forwarder))                                          # the call never ran on the new session

    def test_an_impostor_403_with_no_trust_proof_keeps_the_session_and_sends_no_bearer(self):
        self.start()
        forwarder = self.forwarder()
        self.send(forwarder, INIT)
        old, credential = forwarder.sid, forwarder.credential
        port, seen = self.squatter(403)
        forwarder.port = port
        (answer,) = self.send(forwarder, BOOT)
        self.assertIn("no new one was started", answer["error"]["message"])
        self.assertEqual((forwarder.sid, forwarder.credential), (old, credential))
        self.assertEqual(seen, [("/mcp/prove", None), ("/mcp/prove-init", None)])       # one recovery attempt; nothing else, and no Authorization
        self.assertNotIn(credential, repr(seen) + self.out.getvalue() + self.err.getvalue())

    def test_a_403_on_an_explicit_initialize_is_its_own_refusal_not_a_recovery_attempt(self):
        """Fable 814061 F1: the trust proof for an initialize is tried once; a 403 on it must not start the session-recovery attempt."""
        self.start()
        forwarder = self.forwarder()
        self.send(forwarder, INIT)
        old, credential = forwarder.sid, forwarder.credential
        port, seen = self.squatter(403)
        forwarder.port = port
        (answer,) = self.send(forwarder, INIT)
        message = answer["error"]["message"]
        self.assertTrue("did not prove itself" in message and "could not be proved" not in message)
        self.assertEqual((forwarder.sid, forwarder.credential), (old, credential))
        self.assertEqual(seen, [("/mcp/prove-init", None)])                             # exactly one proof, and no /mcp request at all
        self.assertNotIn(credential, repr(seen) + self.out.getvalue() + self.err.getvalue())

    def test_a_403_with_an_unusable_trust_key_keeps_the_old_session_and_names_the_class(self):
        self.start()
        forwarder = self.forwarder()
        self.send(forwarder, INIT)
        old, credential = forwarder.sid, forwarder.credential
        self.expire(old)
        (self.trust_dir / canon_trust.FILE).write_text("zz")
        (answer,) = self.send(forwarder, BOOT)
        self.assertIn("canon trust key unavailable: malformed", answer["error"]["message"])
        self.assertEqual((forwarder.sid, forwarder.credential), (old, credential))

    def test_an_explicit_initialize_with_a_stale_session_uses_the_trust_key_and_does_not_need_the_old_credential(self):
        self.start()
        forwarder = self.forwarder()
        self.send(forwarder, INIT)
        old = forwarder.sid
        self.expire(old)
        forwarder.credential = "wrong"
        with mock.patch.object(canon_stdio.attest, "request", wraps=canon_stdio.attest.request) as sent:
            (answer,) = self.send(forwarder, INIT)
        self.assertIn("result", answer)
        self.assertNotEqual(forwarder.sid, old)
        self.assertEqual([call.kwargs["direction"] for call in sent.call_args_list], [canon_stdio.attest.CANON_INIT])

    def test_a_failed_reinitialize_is_one_named_failure_and_a_wrong_credential_is_never_sent_and_keeps_the_session(self):
        self.start()
        forwarder = self.forwarder()
        self.send(forwarder, INIT)
        sid = forwarder.sid
        with (mock.patch.object(switchboard_canon.STORE, "check", return_value="unknown"),
              mock.patch.object(switchboard_canon.STORE, "mint", side_effect=canon_sessions.StoreError("full"))):
            (answer,) = self.send(forwarder, BOOT)
        self.assertTrue(answer["error"]["code"] == -32000 and "a new one was refused" in answer["error"]["message"])
        self.assertEqual(forwarder.sid, sid)
        good, forwarder.credential = forwarder.credential, "wrong"
        (refused,) = self.send(forwarder, BOOT)                     # S2: the wrong credential cannot prove, so it is not sent at all
        self.assertEqual(refused["error"]["code"], -32000)
        self.assertIn("did not prove itself", refused["error"]["message"])
        self.assertEqual((forwarder.sid, len(self.out.getvalue().splitlines())), (sid, 3))
        forwarder.credential = good
        (booted,) = self.send(forwarder, BOOT)
        self.assertFalse(booted["result"]["isError"])

    def test_the_route_off_is_named_as_off_not_as_an_expired_session(self):
        self.start(canon=False)
        forwarder = self.forwarder()
        (answer,) = self.send(forwarder, INIT)
        self.assertEqual((answer["id"], answer["error"]["code"]), (1, -32000))
        self.assertIn("canon route is off", answer["error"]["message"])
        self.assertIsNone(forwarder.sid)

    def test_an_unreachable_switchboard_and_a_router_refusal_are_named_errors_with_the_request_id(self):
        self.trust()
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            dead = probe.getsockname()[1]
        forwarder = self.forwarder(dead)
        (answer,) = self.send(forwarder, INIT)
        self.assertTrue(answer["error"]["code"] == -32000 and "unreachable" in answer["error"]["message"])
        with mock.patch.object(canon_stdio.attest, "request", return_value=(421, b'{"error": "bad host"}', {})):
            (answer,) = self.send(forwarder, BOOT)
        self.assertEqual((answer["id"], answer["error"]["code"]), (2, -32000))
        self.assertIn("421", answer["error"]["message"])
        self.assertIn("bad host", answer["error"]["message"])
        self.send(forwarder, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertIn("unreachable", self.err.getvalue())                               # a notification fails on stderr only

    # ---- G81 Track D S2: the switchboard proves itself before anything goes out
    def squatter(self, code=200):
        """A listener that answers every proof with a wrong one (a 200 with a bad proof, or `code` with an error); -> (port, the (path,
        Authorization) of every request it got)."""
        seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                seen.append((self.path, self.headers.get("Authorization")))
                body = json.dumps({"proof": "0" * 64} if code == 200 else {"error": "no"}).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close()))
        return srv.server_address[1], seen

    def test_a_squatter_at_initialize_never_receives_the_initialize_and_no_session_starts(self):
        self.trust()
        port, seen = self.squatter()
        forwarder = self.forwarder(port)
        (answer,) = self.send(forwarder, INIT)
        self.assertEqual((answer["id"], answer["error"]["code"]), (1, -32000))
        self.assertIn("did not prove itself", answer["error"]["message"])
        self.assertEqual(([path for path, _ in seen], forwarder.sid), (["/mcp/prove-init"], None))

    def test_a_squatter_that_appears_after_initialize_gets_no_credential(self):
        self.start()
        forwarder = self.forwarder()
        self.send(forwarder, INIT)
        port, seen = self.squatter()
        forwarder.port = port
        (answer,) = self.send(forwarder, BOOT)
        self.assertIn("did not prove itself", answer["error"]["message"])
        self.assertEqual([path for path, _ in seen], ["/mcp/prove"])
        self.assertNotIn(forwarder.credential, repr(seen) + self.out.getvalue() + self.err.getvalue())

    def test_a_missing_or_malformed_trust_key_sends_nothing_and_names_the_class(self):
        self.start()
        for kind, write in (("malformed", lambda path: path.write_text("zz")), ("missing", lambda path: path.unlink())):
            forwarder = self.forwarder()
            write(self.trust_dir / canon_trust.FILE)
            with mock.patch.object(canon_stdio.attest, "request") as sent:
                (answer,) = self.send(forwarder, INIT)
            sent.assert_not_called()
            self.assertIn(f"canon trust key unavailable: {kind}", answer["error"]["message"])
            self.assertIsNone(forwarder.sid)

    def test_initialize_and_a_reinitialize_use_the_trust_key_and_a_session_call_uses_the_session_key(self):
        self.start()
        forwarder = self.forwarder()
        with mock.patch.object(canon_stdio.attest, "request", wraps=canon_stdio.attest.request) as sent:
            self.send(forwarder, INIT)
            with mock.patch.object(switchboard_canon.STORE, "check", return_value="unknown"):
                self.send(forwarder, BOOT)
            self.send(forwarder, BOOT)
        self.assertEqual([call.kwargs["direction"] for call in sent.call_args_list],
                         [canon_stdio.attest.CANON_INIT, canon_stdio.attest.CANON_SESSION, canon_stdio.attest.CANON_INIT,
                          canon_stdio.attest.CANON_SESSION])

    def test_a_key_replaced_by_hand_is_picked_up_at_the_next_initialize(self):
        self.start()
        (self.trust_dir / canon_trust.FILE).write_text("ab" * 32)
        forwarder = self.forwarder()
        (answer,) = self.send(forwarder, INIT)
        self.assertIn("result", answer)

    def test_an_answer_over_the_cap_is_a_named_error_not_a_cut_line(self):
        self.start()
        forwarder = self.forwarder()
        with mock.patch.object(canon_stdio, "REPLY_CAP", 10):
            (answer,) = self.send(forwarder, INIT)
        self.assertIn("over 10 bytes", answer["error"]["message"])

    def test_main_reads_lines_until_eof_and_exits_clean(self):
        self.start()
        out, err = io.StringIO(), io.StringIO()
        stdin = io.StringIO(json.dumps(INIT) + "\n\n" + json.dumps(BOOT) + "\n")
        self.assertEqual(canon_stdio.main(stdin=stdin, stdout=out, stderr=err, port=self.port), 0)
        lines = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual([line["id"] for line in lines], [1, 2])
        self.assertEqual(err.getvalue(), "")
        self.assertEqual(canon_stdio.main(stdin=io.StringIO(""), stdout=out, stderr=err, port=self.port), 0)
