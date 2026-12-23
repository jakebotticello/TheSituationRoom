"""test_api_launch.py v1.1: billing wiring with fake credentials, reports and RPC only; no vendor or native credential operation."""
import json
import os
from pathlib import Path
import tempfile
import types
import unittest
from unittest import mock

from room import api_keys, auth_mode, codex, codex_spawn, spawn
from room.adapter import AdapterError, SpawnRequest
from room.tests.test_api_auth import DUMMY, FakeCredentials
from room.tests.test_spawn import FakeShim, SPEC, WALLABY


class Launch(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.keys = api_keys.KeyStore(FakeCredentials())
        self.modes = auth_mode.ModeStore(self.root / "modes.json", self.keys)
        patch = mock.patch.object(auth_mode, "ModeStore", return_value=self.modes)
        patch.start()
        self.addCleanup(patch.stop)
        env = mock.patch.dict("os.environ")                  # the box's own key names must not reach a launch under test
        env.start()
        self.addCleanup(env.stop)
        for name in auth_mode.CLAUDE_KEY_ENV:
            os.environ.pop(name, None)

    def api(self, vendor):
        self.keys.set_key(vendor, DUMMY)
        self.modes.save({"vendor": vendor, "auth_mode": "api"})

    def headless(self, spec):
        calls = []
        report = FakeShim(self.root)

        def launch(argv, err, env):
            calls.append(env)
            report(argv)

        with mock.patch.object(spawn, "_launch_headless", side_effect=launch):
            echo = spawn.spawn_chair(spec, chairs=self.root, claude="C:/fake/claude.exe", python="C:/fake/python.exe",
                                     wallaby=WALLABY, trust=lambda *a: None)
        return echo, calls[0]

    def helper_of(self, echo):
        return json.loads(Path(echo["files"]["settings"]).read_text(encoding="utf-8")).get("apiKeyHelper")

    def test_claude_headless_gets_no_key_in_env_and_a_helper_in_settings(self):
        self.api("claude")
        echo, env = self.headless(dict(SPEC, generation=3))
        self.assertNotIn("ANTHROPIC_API_KEY", env)
        self.assertNotIn("ANTHROPIC_AUTH_TOKEN", env)
        self.assertEqual(echo["auth_mode"], "api")
        self.assertEqual(self.helper_of(echo), spawn.api_key_helper("C:/fake/python.exe", SPEC["chair"], 3, echo["session_id"]))
        self.assertNotIn(DUMMY, json.dumps(echo))
        for file in echo["files"].values():
            if Path(file).exists():
                self.assertNotIn(DUMMY, Path(file).read_text(encoding="utf-8"))

    def test_claude_stream_gets_no_key_in_env_a_helper_in_settings_and_keeps_stream_flags(self):
        self.api("claude")
        result = spawn.stream_launch(dict(SPEC, generation=2), chairs=self.root, claude="C:/fake/claude.exe",
                                     python="C:/fake/python.exe", wallaby=WALLABY)
        self.assertNotIn("ANTHROPIC_API_KEY", result["env"])
        self.assertIn("stream-json", result["argv"])
        self.assertEqual(result["echo"]["auth_mode"], "api")
        self.assertNotIn(DUMMY, json.dumps(result["echo"]))
        settings = (result["cdir"] / "settings.json").read_text(encoding="utf-8")
        self.assertNotIn(DUMMY, settings)
        self.assertEqual(json.loads(settings)["apiKeyHelper"],
                         spawn.api_key_helper("C:/fake/python.exe", SPEC["chair"], 2, result["session_id"]))

    def test_a_subscription_launch_writes_no_helper(self):
        echo, env = self.headless(dict(SPEC))
        self.assertIsNone(self.helper_of(echo))
        self.assertEqual(echo["auth_mode"], "sub")
        result = spawn.stream_launch(dict(SPEC), chairs=self.root, claude="C:/fake/claude.exe", python="C:/fake/python.exe",
                                     wallaby=WALLABY)
        self.assertNotIn("apiKeyHelper", json.loads((result["cdir"] / "settings.json").read_text(encoding="utf-8")))

    def test_a_red_launch_adds_red_skips_the_store_and_a_cleared_key_does_not_refuse_it(self):
        self.api("claude")
        self.keys.clear_key("claude")
        with mock.patch.object(self.keys, "is_set", side_effect=AssertionError("red must not touch the key store")), \
                mock.patch.object(self.keys, "for_spawn", side_effect=AssertionError("red must not touch the key store")):
            echo, env = self.headless(dict(SPEC, generation=1, key_control="red"))
        self.assertTrue(self.helper_of(echo).endswith(" --red"))
        self.assertEqual(echo["key_control"], "red")
        self.assertNotIn("ANTHROPIC_API_KEY", env)

    def test_key_control_is_refused_by_name_for_any_other_value_and_in_sub_mode(self):
        with self.assertRaisesRegex(spawn.SpawnError, "key_control must be"):
            spawn.validate(dict(SPEC, key_control="green"))
        with self.assertRaisesRegex(spawn.SpawnError, "only in api mode"):
            spawn.spawn_chair(dict(SPEC, key_control="red"), chairs=self.root / "sub-red", launch=mock.Mock())
        self.assertFalse((self.root / "sub-red").exists())

    def test_a_launch_environment_that_already_carries_a_key_name_refuses_without_printing_it(self):
        self.api("claude")
        for name in auth_mode.CLAUDE_KEY_ENV:
            with mock.patch.dict("os.environ", {name: DUMMY}):
                with self.assertRaisesRegex(spawn.SpawnError, name) as caught:
                    spawn.spawn_chair(dict(SPEC), chairs=self.root / "carried", launch=mock.Mock())
            self.assertNotIn(DUMMY, str(caught.exception))
        self.assertFalse((self.root / "carried").exists())

    def test_unsupported_panes_refuse_before_key_lookup_or_filesystem_side_effect(self):
        self.api("claude")
        self.modes.path.write_text('{"claude":"api","codex":"api"}', encoding="utf-8")        # a stored Codex API choice: the writer now refuses to make one
        untouched = self.root / "no-launch-files"
        with mock.patch.object(self.keys, "for_spawn", side_effect=AssertionError("must not read")):
            with self.assertRaisesRegex(spawn.SpawnError, "Claude terminal"):
                spawn.spawn_chair(dict(SPEC, terminal=True), chairs=untouched, launch=mock.Mock())
            spec = dict(chair="c1", generation=1, workspace=str(untouched / "work"), model="gpt-x", sandbox="read-only",
                        approval="on-request", origin="http://127.0.0.1:5", room_id="scratch", token="fake",
                        python="python", script="C:/fake/hook.py", session_script="C:/fake/session.py")
            with self.assertRaisesRegex(spawn.SpawnError, "Codex TUI"):
                codex_spawn.spawn_pane(spec, chairs=untouched, launch=mock.Mock())
        self.assertFalse(untouched.exists())

    def test_missing_api_key_fails_a_supported_launch_before_files_or_process(self):
        self.api("claude")
        self.keys.clear_key("claude")
        untouched = self.root / "missing-key"
        with self.assertRaisesRegex(spawn.SpawnError, "needs a stored key"):
            spawn.spawn_chair(dict(SPEC), chairs=untouched, launch=mock.Mock())
        self.assertFalse(untouched.exists())

    def codex_spawn(self):
        handle = types.SimpleNamespace(start=mock.Mock(return_value="fake-thread"), model_effective="gpt-x", rpc=None,
                                       rollout="C:/fake/rollout", thread_id="fake-thread")
        factory = mock.Mock(return_value=handle)
        fleet = codex.Fleet(("c1",), lambda c: self.root / "work", mock.Mock(), factory=factory,
                            validate=False, model_of=lambda c: "gpt-x")
        fleet.archive_waiting = mock.Mock()
        return fleet, factory, handle

    def test_a_codex_api_spawn_hands_the_chair_the_mode_and_no_key_and_reads_no_key_itself(self):
        self.api("codex")
        fleet, factory, handle = self.codex_spawn()
        with mock.patch.object(codex, "chair_temp", return_value={"skipped": "test fixture"}), \
                mock.patch.object(self.keys, "for_spawn", side_effect=AssertionError("the chair's start reads the key, not the spawn")):
            echo, _ = fleet.adapter("c1").spawn(SpawnRequest("c1", "fake-token", "http://127.0.0.1:5", generation=1))
        self.assertEqual((echo["auth_mode"], handle.auth_mode), ("api", "api"))
        env = factory.call_args.kwargs["env"]
        for name in (*auth_mode.CODEX_KEY_ENV, *auth_mode.CLAUDE_KEY_ENV):
            self.assertNotIn(name, env)
        self.assertNotIn(DUMMY, json.dumps(echo, default=str))

    def test_a_codex_api_spawn_whose_env_carries_a_codex_key_name_refuses_before_any_app_server(self):
        self.api("codex")
        fleet, factory, _ = self.codex_spawn()
        for name in auth_mode.CODEX_KEY_ENV:
            with mock.patch.dict("os.environ", {name: DUMMY}), \
                    mock.patch.object(codex, "chair_temp", return_value={"skipped": "test fixture"}):
                with self.assertRaisesRegex(AdapterError, name) as caught:
                    fleet.adapter("c1").spawn(SpawnRequest("c1", "fake-token", "http://127.0.0.1:5", generation=1))
            self.assertNotIn(DUMMY, str(caught.exception))
        factory.assert_not_called()

    def test_codex_provider_mode_check_is_read_only_and_does_not_echo_raw_account(self):
        chair = codex.CodexChair("c1", self.root, "http://127.0.0.1:5/mcp", "fake-token", mock.Mock(), env={}, validate=False)
        chair.rpc = mock.Mock()
        for mode, kind in (("api", "apiKey"), ("sub", "chatgpt")):
            chair.auth_mode = mode
            chair.rpc.request.return_value = {"account": {"type": kind}}
            chair._gate_account()
            chair.rpc.request.assert_called_with("account/read", {"refreshToken": False}, timeout=codex.RPC_TIMEOUT_S)
        for response in ({"account": None}, {"account": {"type": "apiKey", "email": DUMMY}}, []):
            chair.auth_mode = "sub"
            chair.rpc.request.return_value = response
            with self.assertRaisesRegex(codex.CodexError, "does not match") as caught:
                chair._gate_account()
            self.assertNotIn(DUMMY, str(caught.exception))
        chair.rpc.request.side_effect = codex.CodexError(DUMMY)
        with self.assertRaisesRegex(codex.CodexError, "could not be checked") as caught:
            chair._gate_account()
        self.assertNotIn(DUMMY, str(caught.exception))


if __name__ == "__main__":
    unittest.main()
