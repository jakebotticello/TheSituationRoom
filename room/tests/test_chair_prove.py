"""G81 Track D S0: the room's prove routes for a chair (POST /api/chair/prove) and a guest (POST /guest/prove), over a real server and
attest.request, synthetic tokens only.

    python -m unittest room.tests.test_chair_prove
"""
import json

from room import attest, config, server
from room.tests import test_guests
from room.tests.test_guests import rpc

PLAIN = {"Content-Type": "application/json"}


class Proves(test_guests.Base):
    def chair_go(self, chair, token, **over):
        args = dict(token=attest.derive(token), direction=attest.CHAIR_CALL, sender=chair, recipient=config.PROJECT,
                    prove_path="/api/chair/prove", extra={"chair": chair}, proofs=True, method="POST", path="/mcp", timeout=10,
                    body=json.dumps(rpc("tools/list")).encode(),
                    headers={**PLAIN, "X-Room-Chair": chair, "Authorization": f"Bearer {token}"})
        args.update(over)
        return attest.request(self.srv.server_address[1], **args)

    def guest_go(self, name, token, **over):
        args = dict(token=attest.derive(token), direction=attest.GUEST_CALL, sender=name, recipient=config.PROJECT,
                    prove_path="/guest/prove", extra={"guest": name}, method="POST", path="/guest/mcp", timeout=10,
                    body=json.dumps(rpc("tools/list")).encode(),
                    headers={**PLAIN, "X-Room-Guest": name, "Authorization": f"Bearer {token}"})
        args.update(over)
        return attest.request(self.srv.server_address[1], **args)

    def challenge(self, path, **body):
        return self._post(path, {"nonce": attest.new_nonce(), **body}, PLAIN)

    # ---- chair
    def test_a_chair_proves_with_its_legacy_key_and_every_generation_and_each_token_passes_the_real_gate(self):
        tokens = {"legacy": self.chairs.mint("cc1"), "g2": self.chairs.mint("cc1", 2), "g3": self.chairs.mint("cc1", 3)}
        self.assertEqual(len(set(tokens.values())), 3)
        for name, token in tokens.items():
            with self.subTest(key=name):
                status, raw = self.chair_go("cc1", token)
                self.assertEqual(status, 200, raw)

    def test_the_reply_holds_one_proof_per_live_key_in_a_strict_shape(self):
        tokens = [self.chairs.mint("cc1"), self.chairs.mint("cc1", 2)]
        nonce = attest.new_nonce()
        code, out = self._post("/api/chair/prove", {"nonce": nonce, "chair": "cc1"}, PLAIN)
        self.assertEqual((code, set(out)), (200, {"proofs"}))
        port = self.srv.server_address[1]
        self.assertEqual(sorted(out["proofs"]), sorted(attest.mac(attest.derive(t), attest.CHAIR_CALL, "cc1", config.PROJECT, port, nonce) for t in tokens))

    def test_a_revoked_or_wrong_token_never_sees_the_bearer(self):
        old, new = self.chairs.mint("cc1", 2), self.chairs.mint("cc1", 3)
        self.chairs.revoke("cc1", 2)
        for name, token in (("revoked", old), ("never-issued", "z" * 43), ("another-chairs", self.chairs.mint("cc2"))):
            with self.subTest(case=name), self.assertRaises(attest.ProofRefused):
                self.chair_go("cc1", token)
        self.assertEqual(self.chair_go("cc1", new)[0], 200)

    def test_an_unknown_malformed_or_keyless_chair_gets_the_one_fixed_403(self):
        answers = {json.dumps(self.challenge("/api/chair/prove", chair=c)) for c in ("nobody", "", "A b", "x" * 80, "cc1.g2", 5)}
        self.assertEqual(len(answers), 1, answers)
        code, out = json.loads(answers.pop())
        self.assertEqual((code, server.CHAIR_PROVE_REFUSED in json.dumps(out)), (403, True))

    def test_more_live_keys_than_a_reply_holds_is_refused_by_name_never_cut(self):
        tokens = [self.chairs.mint("cc1")] + [self.chairs.mint("cc1", g) for g in range(2, attest.MAX_PROOFS + 2)]
        self.assertEqual(len(tokens), attest.MAX_PROOFS + 1)
        code, out = self.challenge("/api/chair/prove", chair="cc1")
        self.assertEqual(code, 409)
        self.assertIn(f"{attest.MAX_PROOFS + 1} live keys", json.dumps(out))
        with self.assertRaises(attest.ProofRefused):
            self.chair_go("cc1", tokens[0])
        self.chairs.revoke("cc1", attest.MAX_PROOFS + 1)                       # back to eight: proved again
        self.assertEqual(self.chair_go("cc1", tokens[0])[0], 200)

    def test_an_unhandled_or_missing_key_is_refused_by_name(self):
        nonce = attest.new_nonce()
        for body, text in (({"nonce": nonce, "chair": "cc1", "x": 1}, "does not handle ['x']"), ({"nonce": nonce}, "missing ['chair']"),
                           ({"nonce": "zz", "chair": "cc1"}, "32 lowercase hex")):
            with self.subTest(body=body):
                code, out = self._post("/api/chair/prove", body, PLAIN)
                self.assertEqual(code, 400)
                self.assertIn(text, json.dumps(out))

    def test_proving_changes_no_chair_token_state(self):
        self.chairs.mint("cc1", 2)
        before = (self.dir / "chair_tokens.json").read_bytes()
        self.assertEqual(self.challenge("/api/chair/prove", chair="cc1")[0], 200)
        self.assertEqual((self.dir / "chair_tokens.json").read_bytes(), before)

    def test_the_proof_carries_no_token(self):
        token = self.chairs.mint("cc1", 2)
        raw = json.dumps(self.challenge("/api/chair/prove", chair="cc1")[1])
        self.assertNotIn(token, raw)

    # ---- guest
    def test_a_guest_proves_and_its_token_passes_the_real_gate(self):
        _, token = self.add()
        self.assertEqual(self.guest_go("cowork", token)[0], 200)

    def test_a_wrong_or_revoked_guest_token_never_sees_the_bearer(self):
        _, token = self.add()
        _, other = self.add("chatgpt")
        for name, tok in (("other-guests", other), ("invented", "z" * 43)):
            with self.subTest(case=name), self.assertRaises(attest.ProofRefused):
                self.guest_go("cowork", tok)
        self.guests.revoke("cowork")
        with self.assertRaises(attest.ProofRefused):
            self.guest_go("cowork", token)

    def test_an_unknown_malformed_or_revoked_guest_gets_the_one_fixed_403(self):
        self.add()
        self.add("chatgpt")
        self.guests.revoke("chatgpt")
        answers = {json.dumps(self.challenge("/guest/prove", guest=g)) for g in ("ghost", "chatgpt", "Cowork", "", "a" * 40)}
        self.assertEqual(len(answers), 1, answers)
        code, out = json.loads(answers.pop())
        self.assertEqual((code, server.GUEST_PROVE_REFUSED in json.dumps(out)), (403, True))

    def test_a_guest_proof_stamps_nothing_and_carries_no_token(self):
        _, token = self.add()
        code, out = self.challenge("/guest/prove", guest="cowork")
        self.assertEqual((code, set(out)), (200, {"proof"}))
        self.assertNotIn(token, json.dumps(out))
        self.assertNotIn("cowork", self.guests.last_seen)
