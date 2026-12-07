"""G81 Track D S3b: the chair's room MCP is a stdio shim that proves the room before the bearer goes. Synthetic only: a stand-in room
(hook_room.Proving) on an ephemeral loopback port and a fake token; no live file, port or credential.

    python -m unittest room.tests.test_chair_mcp
"""
import io
import json
import os
import pathlib
import subprocess
import sys
import unittest
from unittest import mock

from room import chair_mcp
from room.tests import hook_room

SECRET = "tok-FAKESECRET-123"
LIST = {"jsonrpc": "2.0", "id": 7, "method": "tools/list"}


class Answers(hook_room.Proving):
    token = SECRET

    def real(self, body):
        if "id" not in body:
            return self.reply(202, b"")
        self.reply(200, json.dumps({"jsonrpc": "2.0", "id": body["id"], "result": {"tools": []}}).encode())


class Squatter(Answers):
    token = "not-the-chair-key"


class Refuses(Answers):
    def real(self, body):
        self.reply(403, b'{"error": "refused", "detail": "ROOM SAYS A PRIVATE THING"}')


class Stalls(Answers):
    def real(self, body):
        self.close_connection = True                                  # accepts the call, answers nothing, hangs up


class Shim(unittest.TestCase):
    def run_shim(self, url, *messages, **env):
        stdin = io.StringIO("".join((m if isinstance(m, str) else json.dumps(m)) + "\n" for m in messages))
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, hook_room.env(url, ROOM_CHAIR_TOKEN=SECRET, **env)):
            self.assertEqual(chair_mcp.main(stdin, out, err), 0)
        self.assertNotIn(SECRET, out.getvalue() + err.getvalue())              # the credential is never shown, on any path
        return [json.loads(line) for line in out.getvalue().splitlines()], err.getvalue()

    def test_a_proved_room_gets_the_call_and_its_answer_is_relayed_whole(self):
        url = hook_room.serve(self, Answers)
        out, _ = self.run_shim(url, LIST)
        self.assertEqual(out, [{"jsonrpc": "2.0", "id": 7, "result": {"tools": []}}])
        self.assertEqual([path for path, _ in self.last_server.seen], ["/api/chair/prove", "/mcp"])
        self.assertEqual(self.last_server.seen[0][1], None)                    # the proof carries no bearer
        self.assertEqual(self.last_server.seen[1][1], f"Bearer {SECRET}")

    def test_a_notification_writes_nothing(self):
        url = hook_room.serve(self, Answers)
        out, err = self.run_shim(url, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertEqual((out, err), ([], ""))

    def test_a_squatter_gets_no_bearer_and_the_call_is_a_named_refusal_with_its_id(self):
        url = hook_room.serve(self, Squatter)
        out, _ = self.run_shim(url, LIST)
        self.assertEqual((out[0]["id"], out[0]["error"]["code"], out[0]["error"]["data"]), (7, -32000, {"class": "refused"}))
        self.assertEqual(self.last_server.seen, [("/api/chair/prove", None)])  # no /mcp at all, no Authorization anywhere

    def test_a_non_200_is_a_named_status_never_the_rooms_own_words(self):
        out, _ = self.run_shim(hook_room.serve(self, Refuses), LIST)
        self.assertEqual(out[0]["error"]["data"], {"class": "http"})
        self.assertIn("403", out[0]["error"]["message"])
        self.assertNotIn("PRIVATE", json.dumps(out))

    def test_a_call_that_began_to_leave_is_said_to_have_maybe_acted_and_is_not_retried(self):
        out, _ = self.run_shim(hook_room.serve(self, Stalls), LIST)
        self.assertEqual(out[0]["error"]["data"], {"class": "maybe"})
        self.assertIn("may have acted", out[0]["error"]["message"])
        self.assertEqual([path for path, _ in self.last_server.seen], ["/api/chair/prove", "/mcp"])       # exactly one real attempt

    def test_a_200_over_the_cap_is_a_named_error_not_a_cut_line(self):
        url = hook_room.serve(self, Answers)
        with mock.patch.object(chair_mcp, "REPLY_CAP", 10):
            out, _ = self.run_shim(url, LIST)
        self.assertEqual(out[0]["error"]["data"], {"class": "overflow"})

    def test_a_malformed_room_url_with_a_fake_secret_is_named_and_never_echoed_and_nothing_is_dialed(self):
        bad = "http://user:FAKESECRET@127.0.0.1:9/p?k=FAKESECRET"
        with mock.patch("room.attest.request") as dial:
            out, err = self.run_shim(bad, LIST)
        self.assertEqual(out[0]["error"]["data"], {"class": "url"})
        self.assertNotIn("FAKESECRET", json.dumps(out) + err)
        dial.assert_not_called()

    def test_a_notification_that_fails_is_a_stderr_line_not_a_made_up_answer(self):
        out, err = self.run_shim(hook_room.serve(self, Squatter), {"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertEqual(out, [])
        self.assertIn("refused", err)

    def test_a_line_that_is_not_json_is_dropped_loudly_and_nothing_is_dialed(self):
        with mock.patch("room.attest.request") as dial:
            out, err = self.run_shim("http://127.0.0.1:9", "this is not json")
        self.assertEqual(out, [])
        self.assertIn("not JSON", err)
        dial.assert_not_called()

    def test_run_as_a_bare_script_with_no_room_env_it_says_env_and_exits_zero(self):
        script = pathlib.Path(chair_mcp.__file__)
        env = {k: v for k, v in os.environ.items() if not k.startswith("ROOM_")}
        done = subprocess.run([sys.executable, str(script)], input=json.dumps(LIST) + "\n", capture_output=True, text=True, env=env,
                              cwd=str(script.parent), timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout)["error"]["data"], {"class": "env"})


if __name__ == "__main__":
    unittest.main()
