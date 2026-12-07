"""R21 slice 2: a room proves the switchboard holds its outbound token BEFORE the bearer goes, on the one socket the bearer then travels.

    python -m unittest room.tests.test_switchboard_prove

The switchboard is the real one on a real socket; the keys are synthetic.
"""
import http.client
import json
import pathlib
import tempfile
import threading
import unittest
from unittest import mock

from room import attest, registry, service, switchboard, switchboard_creds as creds, switchboard_port
from room.tests.switchboard_flags import FLAGS_OFF

ALPHA = "a" * 40
BETA = "b" * 40
DELIVER = "d" * 40
NONCE = "0123456789abcdef" * 2


class Rig(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.homes = {}
        self.store = creds.Store(self.root / "secret", registered=lambda: {"alpha", "beta"}, homes=self.home)
        self.put("room", "alpha", ALPHA)
        self.put("room", "beta", BETA)
        self.put("room", "gamma", "g" * 40)                      # a token file for a room that is not registered
        self.put("deliver", "delta", DELIVER)                    # a delivery token alone is no outbound verifier
        patch = mock.patch.object(registry, "load", lambda *a, **k: {})
        patch.start()
        self.addCleanup(patch.stop)
        self.srv = switchboard.Switchboard(port=0, credentials=self.store, flags=FLAGS_OFF)
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.port = self.srv.server_address[1]
        patch = mock.patch.object(switchboard_port, "PORT", self.port)
        patch.start()
        self.addCleanup(patch.stop)

    def home(self, room_id):
        return str(self.homes[room_id])

    def put(self, folder, room_id, token):
        path = self.root / "secret" / folder / (room_id + creds.SUFFIX)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(token, encoding="ascii")

    def prove(self, body):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        self.addCleanup(conn.close)
        conn.request("POST", switchboard.PROVE_PATH, json.dumps(body).encode(), {"Content-Type": "application/json"})
        reply = conn.getresponse()
        return reply, json.loads(reply.read())


class Route(Rig):
    def test_the_proof_binds_the_callers_key_the_switchboard_and_its_own_port(self):
        reply, doc = self.prove({"nonce": NONCE, "caller": "alpha"})
        self.assertEqual(reply.status, 200)
        self.assertEqual(doc, {"proof": attest.mac(ALPHA, attest.SWITCHBOARD_CALL, "alpha", "switchboard", self.port, NONCE)})
        self.assertNotEqual(doc["proof"], attest.mac(BETA, attest.SWITCHBOARD_CALL, "alpha", "switchboard", self.port, NONCE))
        self.assertNotEqual(doc["proof"], attest.mac(ALPHA, attest.SWITCHBOARD_CALL, "alpha", "switchboard", self.port + 1, NONCE))
        self.assertNotEqual(doc["proof"], attest.mac(ALPHA, attest.LETTER_DELIVERY, "alpha", "switchboard", self.port, NONCE))

    def test_the_proof_route_keeps_its_socket_open_and_every_other_post_still_closes(self):
        reply, _ = self.prove({"nonce": NONCE, "caller": "alpha"})
        self.assertFalse(reply.will_close)
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        self.addCleanup(conn.close)
        conn.request("POST", "/api/health", b"{}", {"Content-Type": "application/json"})
        other = conn.getresponse()
        other.read()
        self.assertTrue(other.will_close)

    def test_an_unknown_unregistered_or_delivery_only_caller_gets_the_one_fixed_403(self):
        answers = []
        for caller in ("nobody", "gamma", "delta", "ALPHA", "a" * 200, 7, None, "steward"):
            with self.subTest(caller=caller):
                reply, doc = self.prove({"nonce": NONCE, "caller": caller})
                self.assertEqual(reply.status, 403)
                answers.append(doc)
        self.assertEqual(answers, [{"error": "no proof can be given for that caller"}] * 8)

    def test_a_malformed_challenge_is_refused_by_name(self):
        for body, why in (({"nonce": NONCE}, "caller"), ({"nonce": NONCE, "caller": "alpha", "extra": 1}, "extra"),
                          ({"nonce": "XYZ", "caller": "alpha"}, "nonce"), ([], "JSON object")):
            with self.subTest(body=body):
                reply, doc = self.prove(body)
                self.assertEqual(reply.status, 400)
                self.assertIn(why, doc["error"])


class Round(Rig):
    def test_proof_then_request_on_one_socket_with_the_rooms_own_token(self):
        status, raw = switchboard_port.request(ALPHA, "alpha", method="GET", path="/api/health", timeout=10)
        self.assertEqual((status, json.loads(raw)["service"]), (200, switchboard.SERVICE))

    def test_a_query_is_encoded_after_the_bare_origin_is_checked(self):
        seen = []
        real = http.client.HTTPConnection.request
        with mock.patch.object(http.client.HTTPConnection, "request", lambda self, method, url, *a, **k: (seen.append((method, url)),
                                                                                                        real(self, method, url, *a, **k))[1]):
            switchboard_port.request(ALPHA, "alpha", method="GET", path="/api/health", query={"delivery_id": "a b", "dest_tag": "x&y"}, timeout=10)
        self.assertEqual(seen, [("POST", switchboard.PROVE_PATH), ("GET", "/api/health?delivery_id=a+b&dest_tag=x%26y")])

    def test_a_room_whose_copy_the_switchboard_does_not_hold_is_sent_nothing(self):
        self.put("room", "beta", "z" * 40)
        with mock.patch.object(http.client.HTTPConnection, "request", autospec=True, side_effect=http.client.HTTPConnection.request) as sent:
            with self.assertRaises(attest.ProofRefused):
                switchboard_port.request(BETA, "beta", method="GET", path="/api/health", timeout=10)
        self.assertEqual([call.args[2] for call in sent.call_args_list], [switchboard.PROVE_PATH])       # the bearer request was never made

    def test_a_dead_port_is_not_sent(self):
        self.srv.shutdown()
        self.srv.server_close()
        with self.assertRaises(attest.NotSent) as caught:          # a refusal on Windows can outlast the proof budget: refused or timed out, never sent
            switchboard_port.request(ALPHA, "alpha", method="GET", path="/api/health", timeout=2)
        self.assertIsInstance(caught.exception.cause, OSError)


class Outbound(Rig):
    def test_only_a_registered_callers_own_room_file_answers(self):
        self.assertEqual((self.store.outbound("alpha"), self.store.outbound("beta")), (ALPHA, BETA))
        for caller in ("gamma", "delta", "nobody", "bad id", "", None, 5):
            with self.subTest(caller=caller):
                self.assertIsNone(self.store.outbound(caller))

    def test_a_short_unreadable_or_unreadable_registry_fails_closed(self):
        self.put("room", "alpha", "short")
        self.assertIsNone(self.store.outbound("alpha"))
        (self.root / "secret" / "room" / "beta.token").unlink()
        self.assertIsNone(self.store.outbound("beta"))

        def broken():
            raise registry.RegistryError("unreadable")
        self.assertIsNone(creds.Store(self.root / "secret", registered=broken, homes=self.home).outbound("alpha"))

    def test_the_builtin_steward_answers_only_when_its_own_home_holds_the_copy(self):
        self.put("room", service.ID, "s" * 40)
        self.homes[service.ID] = self.root / "steward_home"
        self.assertIsNone(self.store.outbound(service.ID))                      # a stray verifier its home does not hold
        copy = self.homes[service.ID].joinpath(*creds.ROOM_COPY)
        copy.parent.mkdir(parents=True)
        copy.write_text("s" * 40, encoding="ascii")
        self.assertEqual(self.store.outbound(service.ID), "s" * 40)


if __name__ == "__main__":
    unittest.main()
