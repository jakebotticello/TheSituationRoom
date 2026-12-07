"""G81 Track D S3a: the chair hooks prove the room before their bearer goes. Synthetic only: a stand-in room (hook_room.Proving) on an
ephemeral loopback port, a synthetic token; no live file, port or credential.

    python -m unittest room.tests.test_hook_proof
"""
import io
import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

from room import attest, hook_batch, hook_posttooluse, hook_pretooluse, hook_prompt, hook_stop
from room.tests import hook_room


class Allow(hook_room.Proving):
    def real(self, body):
        self.reply(200, b'{"decision":"allow","reason":"ok"}')


class Squatter(Allow):
    token = "not-the-chair-key"                      # proves with a key the chair does not hold


class Unknown(Allow):
    def do_POST(self):
        if self.path == "/api/chair/prove":
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.server.seen.append((self.path, self.headers.get("Authorization")))
            return self.reply(403, b'{"error": "refused"}')
        super().do_POST()


class Pretool(unittest.TestCase):
    def setUp(self):
        hook_pretooluse._out.update(done=False, sent=False, posted=False)

    def verdict(self, url, **env):
        stdin = io.TextIOWrapper(io.BytesIO(b'{"tool_name":"Read","tool_input":{}}'), encoding="utf-8")
        with (mock.patch.dict(os.environ, hook_room.env(url, **env)), mock.patch.object(sys, "stdin", stdin),
              mock.patch.object(sys, "stdout", io.StringIO()) as out, mock.patch.object(sys, "stderr", io.StringIO())):
            self.assertEqual(hook_pretooluse.main(), 0)
        return json.loads(out.getvalue())["hookSpecificOutput"]

    def test_a_proved_room_gets_the_call_and_its_allow_is_believed(self):
        url = hook_room.serve(self, Allow)
        out = self.verdict(url)
        self.assertEqual(out["permissionDecision"], "allow")
        self.assertEqual([path for path, _ in self.last_server.seen], ["/api/chair/prove", "/api/approve"])
        self.assertEqual(self.last_server.seen[0][1], None)                              # the proof carries no bearer
        self.assertEqual(self.last_server.seen[1][1], "Bearer t")

    def test_a_squatter_gets_no_bearer_and_the_hook_denies_without_a_pending_ask(self):
        url = hook_room.serve(self, Squatter)
        out = self.verdict(url)
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn("did not prove itself", out["permissionDecisionReason"])
        self.assertEqual(self.last_server.seen, [("/api/chair/prove", None)])            # no /api/approve at all, no Authorization anywhere
        self.assertFalse(hook_pretooluse._out["posted"])                                 # a proof failure is never a pending permission ask

    def test_an_unknown_chair_403_on_the_proof_is_a_refusal_and_nothing_is_sent(self):
        out = self.verdict(hook_room.serve(self, Unknown))
        self.assertIn("did not prove itself", out["permissionDecisionReason"])
        self.assertEqual(self.last_server.seen, [("/api/chair/prove", None)])

    def test_a_non_200_is_a_deny_even_if_its_json_says_allow(self):
        class Refuses(hook_room.Proving):
            def real(self, body):
                self.reply(403, b'{"decision":"allow","reason":"ok","detail":"nope"}')
        out = self.verdict(hook_room.serve(self, Refuses))
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn("403: nope", out["permissionDecisionReason"])

    def test_several_live_generations_are_accepted_when_the_chairs_own_is_among_them(self):
        class Generations(Allow):
            proofs = ["an-older-generation", hook_room.TOKEN]
        self.assertEqual(self.verdict(hook_room.serve(self, Generations))["permissionDecision"], "allow")
        class OnlyOthers(Allow):
            proofs = ["an-older-generation", "another"]
        self.assertIn("did not prove itself", self.verdict(hook_room.serve(self, OnlyOthers))["permissionDecisionReason"])

    def test_a_call_that_began_to_leave_and_stalled_is_a_pending_ask(self):
        class Stall(hook_room.Proving):
            def real(self, body):
                self.close_connection = True                                         # accepts the call, answers nothing, hangs up
        out = self.verdict(hook_room.serve(self, Stall))
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertTrue(hook_pretooluse._out["posted"])                              # the real call HAD begun: an ask may be pending

    def test_a_200_over_the_cap_is_a_named_deny_not_a_cut_decision(self):
        class Huge(hook_room.Proving):
            def real(self, body):
                self.reply(200, b'{"decision": "allow", "reason": "' + b"x" * (hook_batch.ANSWER_CAP + 10) + b'"}')
        out = self.verdict(hook_room.serve(self, Huge))
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn("bytes and was not read", out["permissionDecisionReason"])

    def test_a_missing_or_malformed_room_id_is_a_deny_and_nothing_is_dialed(self):
        for bad in ("", "has space", "x" * 65):
            with self.subTest(room_id=bad), mock.patch.object(attest, "request") as dial:
                out = self.verdict("http://127.0.0.1:9", ROOM_ID=bad)
            self.assertEqual(out["permissionDecision"], "deny")
            dial.assert_not_called()

    def test_a_malformed_room_url_with_a_fake_secret_is_never_echoed_and_nothing_is_dialed(self):
        bad = "http://user:FAKESECRET@127.0.0.1:9/p?k=FAKESECRET"
        stdin = io.TextIOWrapper(io.BytesIO(b'{"tool_name":"Read","tool_input":{}}'), encoding="utf-8")
        with (mock.patch.dict(os.environ, hook_room.env(bad)), mock.patch.object(sys, "stdin", stdin),
              mock.patch.object(sys, "stdout", io.StringIO()) as out, mock.patch.object(sys, "stderr", io.StringIO()) as err,
              mock.patch.object(attest, "request") as dial):
            self.assertEqual(hook_pretooluse.main(), 0)
        self.assertEqual(json.loads(out.getvalue())["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertNotIn("FAKESECRET", out.getvalue() + err.getvalue())
        dial.assert_not_called()


class Advisory(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = pathlib.Path(tmp.name)

    def run_hook(self, module, url, stdin="{}"):
        env = hook_room.env(url, ROOM_CHAIR_DIR=str(self.dir))
        with (mock.patch.dict(os.environ, env), mock.patch.object(sys, "stdin", io.StringIO(stdin)),
              mock.patch.object(sys, "stdout", io.StringIO()) as out, mock.patch.object(sys, "stderr", io.StringIO()) as err):
            self.assertEqual(module.main(), 0)                                       # advisory hooks always exit 0
        return out.getvalue(), err.getvalue()

    def test_a_posttool_that_cannot_prove_the_room_says_so_without_calling_it_unreachable_and_sends_no_bearer(self):
        url = hook_room.serve(self, Squatter)
        out, _ = self.run_hook(hook_posttooluse, url)
        line = json.loads(out)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("did not prove itself", line)
        self.assertNotIn("unreachable", line)
        self.assertEqual(self.last_server.seen, [("/api/chair/prove", None)])
        self.assertNotIn("down_since", json.loads((self.dir / "posttool_stamp.json").read_text(encoding="utf-8")))   # no outage clock

    def test_a_stop_hook_that_cannot_prove_keeps_the_stamp_so_the_batch_is_not_acked(self):
        (self.dir / "emitted.json").write_text(json.dumps({"batch": "batch-1"}), encoding="utf-8")
        url = hook_room.serve(self, Squatter)
        self.run_hook(hook_stop, url)
        self.assertEqual(json.loads((self.dir / "emitted.json").read_text(encoding="utf-8")), {"batch": "batch-1"})   # retained: re-sent, never acked
        self.assertEqual(self.last_server.seen, [("/api/chair/prove", None)])

    def test_a_malformed_room_url_with_a_fake_secret_reaches_no_advisory_output_log_or_stamp(self):
        bad = "http://user:FAKESECRET@127.0.0.1:9/p?k=FAKESECRET"
        (self.dir / "emitted.json").write_text(json.dumps({"batch": "batch-1"}), encoding="utf-8")
        for module in (hook_posttooluse, hook_stop, hook_prompt):
            with self.subTest(hook=module.__name__), mock.patch.object(attest, "request") as dial:
                out, err = self.run_hook(module, bad)
            self.assertNotIn("FAKESECRET", out + err)
            dial.assert_not_called()
        for f in self.dir.rglob("*"):
            if f.is_file():
                self.assertNotIn("FAKESECRET", f.read_text(encoding="utf-8", errors="replace"), f.name)

    def test_a_proved_room_acks_through_the_stop_hook_and_clears_the_stamp(self):
        (self.dir / "emitted.json").write_text(json.dumps({"batch": "batch-1"}), encoding="utf-8")
        seen = []
        class Ack(hook_room.Proving):
            def real(self, body):
                seen.append(body)
                self.reply(200, b"{}")
        self.run_hook(hook_stop, hook_room.serve(self, Ack))
        self.assertEqual(seen[0]["emitted"], "batch-1")
        self.assertFalse((self.dir / "emitted.json").exists())


if __name__ == "__main__":
    unittest.main()
