"""Cold review R21 (room/attest.py): a port proves it holds the pair's secret BEFORE the bearer is written, on the one socket the
bearer then travels. Real loopback sockets with synthetic tokens; no room, no live credential.

    python -m unittest room.tests.test_attest
"""
import http.server
import json
import pathlib
import socket
import tempfile
import threading
import types
import unittest
from unittest import mock

from room import attest, config, registry, server, steward_link as link, switchboard_creds as creds

TOKEN = "k" * 43
NONCE = "0123456789abcdef0123456789abcdef"
BEARER = "bearer-" + "b" * 40            # a synthetic credential: it must never reach a port that did not prove


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class Peer:
    """A loopback HTTP/1.1 listener standing in for a room. `behaviour` shapes the proof reply; every request is recorded as
    (connection number, method, path, Authorization)."""

    def __init__(self, behaviour="good", token=TOKEN, direction=attest.STEWARD_CALL, sender="steward", recipient="alpha"):
        self.seen, self.connections, self.behaviour = [], 0, behaviour
        peer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def setup(self):
                super().setup()
                peer.connections += 1
                self.number = peer.connections

            def log_message(self, *args):
                pass

            def _reply(self, status, body, close=False):
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                if close:
                    self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)

            def _handle(self):
                n = int(self.headers.get("Content-Length") or 0)
                data = self.rfile.read(n) if n else b""
                peer.seen.append((self.number, self.command, self.path, self.headers.get("Authorization")))
                if self.path.startswith("/prove"):
                    nonce = json.loads(data)["nonce"]
                    port = peer.server.server_address[1]
                    good = attest.mac(token, direction, sender, recipient, port, nonce)
                    mode = peer.behaviour
                    if mode == "wrong-secret":
                        good = attest.mac("w" * 43, direction, sender, recipient, port, nonce)
                    elif mode == "wrong-port":
                        good = attest.mac(token, direction, sender, recipient, port + 1, nonce)
                    elif mode == "wrong-direction":
                        good = attest.mac(token, attest.STEWARD_EVENT, sender, recipient, port, nonce)
                    body = json.dumps({"proof": good}).encode()
                    if mode == "extra-key":
                        body = json.dumps({"proof": good, "also": 1}).encode()
                    if mode == "too-long":
                        body = json.dumps({"proof": good, "pad": "x" * 400}).encode()
                    if mode == "not-200":
                        return self._reply(403, body, close=True)
                    return self._reply(200, body, close=(mode == "close-after-proof"))
                if peer.behaviour == "drop-after-proof":
                    self.close_connection = True
                    return self.connection.shutdown(socket.SHUT_RDWR)
                return self._reply(200, json.dumps({"ok": True, "method": self.command}).encode())

            do_GET = do_POST = _handle

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def real_requests(self):
        return [row for row in self.seen if not row[2].startswith("/prove")]


class Request(unittest.TestCase):
    def go(self, peer, method="POST", body=b"{}", **over):
        args = dict(token=TOKEN, direction=attest.STEWARD_CALL, sender="steward", recipient="alpha", prove_path="/prove", method=method,
                    path="/act", body=body if method != "GET" else None, timeout=3,
                    headers={"Authorization": f"Bearer {BEARER}"})
        args.update(over)
        return attest.request(peer.port, **args)

    def peer(self, behaviour="good", **kw):
        peer = Peer(behaviour, **kw)
        self.addCleanup(peer.close)
        return peer

    def test_a_good_proof_sends_the_bearer_on_the_same_connection_with_the_callers_method(self):
        peer = self.peer()
        for method in ("POST", "GET"):
            with self.subTest(method=method):
                status, raw = self.go(peer, method=method)
                self.assertEqual((status, json.loads(raw)["method"]), (200, method))
        self.assertEqual(peer.real_requests()[0][3], f"Bearer {BEARER}")
        for number in {row[0] for row in peer.real_requests()}:      # each proof and its request share a connection number
            self.assertEqual([row[2] for row in peer.seen if row[0] == number], ["/prove", "/act"])

    def test_a_squatter_with_the_wrong_secret_port_or_direction_never_sees_the_bearer(self):
        for mode in ("wrong-secret", "wrong-port", "wrong-direction", "extra-key", "too-long", "not-200"):
            peer = self.peer(mode)
            with self.subTest(mode=mode), self.assertRaises(attest.ProofRefused):
                self.go(peer)
            self.assertEqual(peer.real_requests(), [], mode)
            self.assertNotIn(BEARER, repr(peer.seen))

    def test_a_proof_for_another_recipient_or_sender_is_refused(self):
        peer = self.peer()
        for over in (dict(recipient="beta"), dict(sender="alpha"), dict(token="z" * 43)):
            with self.subTest(over=over), self.assertRaises(attest.ProofRefused):
                self.go(peer, **over)
        self.assertEqual(peer.real_requests(), [])

    def test_a_server_that_closes_after_the_proof_gets_no_bearer_on_any_connection(self):
        peer = self.peer("close-after-proof")
        with self.assertRaises(attest.ProofRefused):
            self.go(peer)
        self.assertEqual(peer.real_requests(), [])          # no reconnect either: a new connection would need a new proof
        self.assertEqual(peer.connections, 1)

    def test_a_connection_dropped_after_the_proof_is_may_have_acted_and_is_not_retried(self):
        peer = self.peer("drop-after-proof")
        with self.assertRaises(attest.MaybeSent):
            self.go(peer)
        self.assertEqual((peer.connections, len(peer.real_requests())), (1, 1))

    def test_nothing_listening_is_not_sent_and_names_the_refusal(self):
        with self.assertRaises(attest.NotSent) as caught:
            attest.request(free_port(), token=TOKEN, direction=attest.STEWARD_CALL, sender="steward", recipient="alpha",
                           prove_path="/prove", method="GET", path="/act", timeout=1, proof_timeout=10)      # Windows takes about 2 s to say refused
        self.assertIsInstance(caught.exception.cause, ConnectionRefusedError)

    def test_a_url_the_transport_would_not_send_a_bearer_to_is_not_sent(self):
        with self.assertRaises(attest.NotSent):
            attest.request(0, token=TOKEN, direction=attest.STEWARD_CALL, sender="steward", recipient="alpha", prove_path="/prove",
                           method="GET", path="/act", timeout=1)

    def test_the_stages_are_marked_in_order(self):
        peer, stages = self.peer(), []
        self.go(peer, mark=stages.append)
        self.assertEqual(stages, ["identity", "opener_start", "opener_end", "headers", "body"])


class Mac(unittest.TestCase):
    def test_every_part_of_the_proof_changes_it(self):
        base = attest.mac(TOKEN, attest.STEWARD_CALL, "steward", "alpha", 8800, NONCE)
        self.assertRegex(base, r"[0-9a-f]{64}")
        variants = (attest.mac("j" * 43, attest.STEWARD_CALL, "steward", "alpha", 8800, NONCE),
                    attest.mac(TOKEN, attest.STEWARD_EVENT, "steward", "alpha", 8800, NONCE),
                    attest.mac(TOKEN, attest.LETTER_DELIVERY, "steward", "alpha", 8800, NONCE),
                    attest.mac(TOKEN, attest.STEWARD_CALL, "other", "alpha", 8800, NONCE),
                    attest.mac(TOKEN, attest.STEWARD_CALL, "steward", "beta", 8800, NONCE),
                    attest.mac(TOKEN, attest.STEWARD_CALL, "steward", "alpha", 8801, NONCE),
                    attest.mac(TOKEN, attest.STEWARD_CALL, "steward", "alpha", 8800, "f" * 32))
        self.assertEqual(len({base, *variants}), 8)
        self.assertEqual(base, attest.mac(TOKEN, attest.STEWARD_CALL, "steward", "alpha", 8800, NONCE))      # deterministic

    def test_an_unknown_direction_or_a_bad_nonce_is_refused(self):
        for direction, nonce in (("nope", NONCE), (attest.STEWARD_CALL, "short"), (attest.STEWARD_CALL, NONCE.upper())):
            with self.subTest(direction=direction, nonce=nonce), self.assertRaises(ValueError):
                attest.mac(TOKEN, direction, "steward", "alpha", 1, nonce)

    def test_a_challenge_takes_exactly_its_keys_and_names_the_rest(self):
        self.assertEqual(attest.challenge({"nonce": NONCE}), NONCE)
        self.assertEqual(attest.challenge({"nonce": NONCE, "caller": "alpha"}, ("caller",)), NONCE)
        for body, text in (({"nonce": NONCE, "x": 1}, "does not handle ['x']"), ({}, "missing ['nonce']"), ([1], "JSON object"),
                           ({"nonce": "zz"}, "32 lowercase hex")):
            with self.subTest(body=body), self.assertRaises(ValueError) as caught:
                attest.challenge(body)
            self.assertIn(text, str(caught.exception))
        with self.assertRaises(ValueError) as caught:
            attest.challenge({"nonce": NONCE}, ("caller",))
        self.assertIn("missing ['caller']", str(caught.exception))


class DerivedKey(unittest.TestCase):
    """G81 Track D: the ProofKey kinds, and the {"proofs": [...]} reply, over real loopback sockets with synthetic tokens."""

    def test_derive_is_the_sha256_of_the_bearer_and_never_of_a_key(self):
        key = attest.derive(BEARER)
        self.assertIsInstance(key, attest.ProofKey)
        self.assertEqual(str(key), __import__("hashlib").sha256(BEARER.encode()).hexdigest())
        for bad in (key, "", None, b"x"):
            with self.subTest(bad=bad), self.assertRaises(TypeError):
                attest.derive(bad)

    def test_of_verifier_takes_only_64_lowercase_hex_and_not_a_key(self):
        good = "a" * 64
        self.assertEqual(attest.ProofKey.of_verifier(good), good)
        for bad in ("a" * 63, "A" * 64, "g" * 64, 5, attest.derive(BEARER)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                attest.ProofKey.of_verifier(bad)

    def test_a_derived_direction_needs_a_key_and_the_old_four_refuse_one(self):
        key = attest.derive(BEARER)
        for direction in attest.DERIVED_DIRECTIONS:
            with self.subTest(direction=direction):
                self.assertRegex(attest.mac(key, direction, "c1", "tsar", 1, NONCE), r"[0-9a-f]{64}")
                with self.assertRaises(TypeError):
                    attest.mac(BEARER, direction, "c1", "tsar", 1, NONCE)
        for direction in (attest.STEWARD_CALL, attest.STEWARD_EVENT, attest.LETTER_DELIVERY, attest.SWITCHBOARD_CALL):
            with self.subTest(direction=direction), self.assertRaises(TypeError):
                attest.mac(key, direction, "steward", "alpha", 1, NONCE)

    def test_canon_init_is_a_derived_direction_and_request_can_return_the_response_headers(self):
        self.assertIn(attest.CANON_INIT, attest.DERIVED_DIRECTIONS)
        key = attest.derive(BEARER)
        with self.assertRaises(TypeError):
            attest.mac(BEARER, attest.CANON_INIT, "forwarder", "switchboard", 1, NONCE)
        port, _ = self._serve(lambda n, p: attest.answer(key, attest.CANON_INIT, "forwarder", "switchboard", p, n))
        status, body, head = attest.request(port, token=key, direction=attest.CANON_INIT, sender="forwarder", recipient="switchboard",
                                            prove_path="/prove", method="POST", path="/act", body=b"{}", timeout=3, want_headers=True)
        self.assertEqual((status, json.loads(body), head.get("Content-Length")), (200, {"ok": True}, str(len(body))))

    def test_the_old_four_directions_are_unchanged(self):
        self.assertEqual(attest.DIRECTIONS[:4], ("steward-call", "steward-event", "letter-delivery", "switchboard-call"))
        self.assertEqual(attest.mac(TOKEN, attest.STEWARD_CALL, "steward", "alpha", 8800, NONCE),
                         __import__("hmac").new(TOKEN.encode(), b"\0".join((b"tsar-prove/1", b"steward-call", b"steward", b"alpha", b"8800",
                                                                              NONCE.encode())), "sha256").hexdigest())

    def test_answer_many_holds_one_to_eight_proofs_and_refuses_the_rest_out_loud(self):
        keys = [attest.derive(f"b{i}") for i in range(9)]
        out = attest.answer_many(keys[:8], attest.CHAIR_CALL, "c1", "tsar", 7, NONCE)
        self.assertEqual(len(out["proofs"]), 8)
        self.assertEqual(out["proofs"][0], attest.mac(keys[0], attest.CHAIR_CALL, "c1", "tsar", 7, NONCE))
        for bad in ([], keys):
            with self.subTest(n=len(bad)), self.assertRaises(ValueError):
                attest.answer_many(bad, attest.CHAIR_CALL, "c1", "tsar", 7, NONCE)

    def _serve(self, make_reply, keys=None):
        seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_POST(self):
                data = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                seen.append((self.path, self.headers.get("Authorization")))
                body = json.dumps(make_reply(json.loads(data).get("nonce"), self.server.server_address[1])).encode() \
                    if self.path == "/prove" else b'{"ok": true}'
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close()))
        return server.server_address[1], seen

    def _ask(self, port, key=None):
        return attest.request(port, token=key or attest.derive(BEARER), direction=attest.CHAIR_CALL, sender="c1", recipient="tsar",
                              prove_path="/prove", method="POST", path="/act", body=b"{}", timeout=3, proofs=True,
                              headers={"Authorization": f"Bearer {BEARER}"})

    def test_the_bearer_goes_only_when_this_callers_proof_is_in_the_list_at_any_position(self):
        mine, others = attest.derive(BEARER), [attest.derive(f"other-{i}") for i in range(2)]
        for position in (0, 1, 2):
            keys = others[:position] + [mine] + others[position:]
            port, seen = self._serve(lambda n, p, keys=keys: attest.answer_many(keys, attest.CHAIR_CALL, "c1", "tsar", p, n))
            with self.subTest(position=position):
                self.assertEqual(self._ask(port)[0], 200)
                self.assertEqual([row[1] for row in seen if row[0] == "/act"], [f"Bearer {BEARER}"])

    def test_a_list_without_this_proof_or_of_the_wrong_shape_never_sees_the_bearer(self):
        mine, other = attest.derive(BEARER), attest.derive("other")
        good = lambda keys: (lambda n, p: attest.answer_many(keys, attest.CHAIR_CALL, "c1", "tsar", p, n))      # noqa: E731
        replies = {
            "not-in-list": good([other]),
            "single-proof-shape": lambda n, p: {"proof": attest.mac(mine, attest.CHAIR_CALL, "c1", "tsar", p, n)},
            "extra-key": lambda n, p: {**good([mine])(n, p), "also": 1},
            "empty": lambda n, p: {"proofs": []},
            "nine": lambda n, p: {"proofs": [attest.mac(mine, attest.CHAIR_CALL, "c1", "tsar", p, n)] * 9},
            "not-hex": lambda n, p: {"proofs": ["z" * 64]},
            "not-a-list": lambda n, p: {"proofs": attest.mac(mine, attest.CHAIR_CALL, "c1", "tsar", p, n)},
            "wrong-port": lambda n, p: {"proofs": [attest.mac(mine, attest.CHAIR_CALL, "c1", "tsar", p + 1, n)]},
            "wrong-direction": lambda n, p: {"proofs": [attest.mac(mine, attest.GUEST_CALL, "c1", "tsar", p, n)]},
        }
        for name, reply in replies.items():
            port, seen = self._serve(reply)
            with self.subTest(reply=name), self.assertRaises(attest.ProofRefused):
                self._ask(port)
            self.assertEqual([row for row in seen if row[0] == "/act"], [], name)

    def test_a_single_proof_leg_refuses_a_proofs_shaped_reply(self):
        mine = attest.derive(BEARER)
        port, seen = self._serve(lambda n, p: attest.answer_many([mine], attest.CHAIR_CALL, "c1", "tsar", p, n))
        with self.assertRaises(attest.ProofRefused):
            attest.request(port, token=mine, direction=attest.CHAIR_CALL, sender="c1", recipient="tsar", prove_path="/prove",
                           method="POST", path="/act", body=b"{}", timeout=3)
        self.assertEqual([row for row in seen if row[0] == "/act"], [])

    def test_a_proofs_reply_over_its_own_cap_is_a_failed_proof(self):
        mine = attest.derive(BEARER)
        port, seen = self._serve(lambda n, p: {**attest.answer_many([mine], attest.CHAIR_CALL, "c1", "tsar", p, n), "pad": "x" * 1100})
        with self.assertRaises(attest.ProofRefused):
            self._ask(port)
        self.assertEqual([row for row in seen if row[0] == "/act"], [])

    def test_the_hook_import_fallback_works_as_a_bare_script(self):
        import subprocess
        import sys
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import attest; "
                "print(attest.derive('x') == attest.ProofKey.of_verifier(str(attest.derive('x'))))")
        out = subprocess.run([sys.executable, "-I", "-c", code, str(pathlib.Path(attest.__file__).parent)],
                             capture_output=True, text=True, timeout=30)
        self.assertEqual((out.returncode, out.stdout.strip()), (0, "True"), out.stderr)


class Route(unittest.TestCase):
    """server.Handler._prove: the responder's side, with a stand-in handler (the real route table and socket are the integration walk)."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = pathlib.Path(tmp.name) / "home"
        (self.home / "state" / link.LINK_DIR).mkdir(parents=True)
        self.state = self.home / "state"
        self.sent, self.errors = [], []
        for patch in (mock.patch.object(config, "ROOM_HOME", self.home), mock.patch.object(config, "STATE", self.state),
                      mock.patch.object(config, "PROJECT", "alpha"), mock.patch.object(config, "LETTERS_IN", True),
                      mock.patch.object(registry, "load", lambda *a, **k: {"alpha": {}, "beta": {}, "steward": {}})):
            patch.start()
            self.addCleanup(patch.stop)

    def run_route(self, kind, body, steward_room=False):
        handler = types.SimpleNamespace(server=types.SimpleNamespace(server_address=("127.0.0.1", 8800)), path="/p", close_connection=False,
                                        _json_body=lambda: body, _send=lambda code, doc: self.sent.append((code, doc)),
                                        _error=lambda code, *a: self.errors.append(code))
        with mock.patch.object(server.steward, "is_steward_room", return_value=steward_room):
            return server.Handler._prove(handler, kind)

    def token(self, *parts, text=TOKEN):
        path = self.home.joinpath(*parts)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="ascii")

    def test_the_call_proof_binds_the_steward_this_room_and_this_port_and_uses_the_calls_verifier(self):
        self.token(*link.ROOM_IN)
        self.run_route("call", {"nonce": NONCE})
        self.assertEqual(self.sent, [(200, {"proof": attest.mac(TOKEN, attest.STEWARD_CALL, "steward", "alpha", 8800, NONCE)})])

    def test_a_missing_or_short_verifier_is_the_one_fixed_403_and_a_bad_body_is_a_400_by_name(self):
        for text in (None, "short"):
            if text:
                self.token(*link.ROOM_IN, text=text)
            with self.assertRaises(server.RoomError) as caught:
                self.run_route("call", {"nonce": NONCE})
            self.assertEqual((caught.exception.status, caught.exception.detail), (403, link.REFUSED))
        with self.assertRaises(server.RoomError) as caught:
            self.run_route("call", {"nonce": NONCE, "room": "beta"})
        self.assertEqual(caught.exception.status, 400)
        self.assertIn("does not handle ['room']", caught.exception.detail)
        self.assertEqual(self.sent, [])

    def test_the_event_proof_selects_only_the_named_callers_own_in_file_and_never_the_calls_key(self):
        self.token("state", link.LINK_DIR, "beta.in", text="b" * 43)
        self.token(*link.ROOM_IN, text="c" * 43)                      # the calls verifier: must never be the key
        self.run_route("event", {"nonce": NONCE, "caller": "beta"}, steward_room=True)
        self.assertEqual(self.sent, [(200, {"proof": attest.mac("b" * 43, attest.STEWARD_EVENT, "beta", "steward", 8800, NONCE)})])
        for caller in ("gamma", "steward", "../x", 7, "alpha"):      # unregistered, the steward itself, a path, a non-string, no file
            with self.subTest(caller=caller), self.assertRaises(server.RoomError) as caught:
                self.run_route("event", {"nonce": NONCE, "caller": caller}, steward_room=True)
            self.assertEqual((caught.exception.status, caught.exception.detail), (403, link.REFUSED))

    def test_the_event_proof_is_a_404_off_the_steward_room_and_the_letter_proof_off_without_letters_in(self):
        self.run_route("event", {"nonce": NONCE, "caller": "beta"}, steward_room=False)
        with mock.patch.object(config, "LETTERS_IN", False):
            self.run_route("letters", {"nonce": NONCE})
        self.assertEqual((self.errors, self.sent), ([404, 404], []))

    def test_the_letter_proof_uses_the_delivery_verifier_and_names_the_switchboard_as_sender(self):
        self.token(*creds.DELIVER_COPY, text="d" * 43)
        self.run_route("letters", {"nonce": NONCE})
        self.assertEqual(self.sent, [(200, {"proof": attest.mac("d" * 43, attest.LETTER_DELIVERY, "switchboard", "alpha", 8800, NONCE)})])


if __name__ == "__main__":
    unittest.main()
